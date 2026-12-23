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

"""
Conference app builder.

Takes the single CLEAN, FINAL data artifact a processor produces
(conference_data.json) and turns it into a self-contained phone-friendly HTML
app.

The processors do ALL conference-specific processing — author/speaker
upgrading, presider scraping + backfilling, synthesized codes, session/talk
type classification, abstract LaTeX rendering, etc. — and bundle the result
into conference_data.json. This builder does only two things:

  1. Affiliation SHORTENING. The JSON carries author affiliations and presider
     affiliations as RAW strings; this builder runs build_affiliation_map.py
     (kept as-is) over the JSON's affiliation sources and applies the resulting
     map to derive the short forms the app renders (inst_shorts, speaker_aff,
     last_aff, presider_aff_short). The map module reads the same neutral
     "affiliation_sources" list directly, so the builder just hands it through.
     This is the only piece of conference processing that intentionally stays
     here.
  2. HTML templating. Splice the (now affiliation-enriched) data into the HTML
     template and write conference_app.html.

Input  (same directory as this script): conference_data.json
Output (same directory):                conference_app.html

JSON shape (produced by the processors — see build_conference_data there). The
schema is SOURCE-AGNOSTIC: nothing names where a value came from, so a
completely different conference with a completely different processor can
emit the same shape.
  {
    "conference_name": "Conference Name Year",
    "timezone": "Region/City",             # the zone the program's times are in
    "curator": {name, affiliation, link},  # OPTIONAL credit, shown in About
    "sessions": [ {code, title, tags, date, location, short_location,
                   presider, presider_aff (RAW), details, start_ts, end_ts,
                   color,
                   talks: [ {code, title, number, start_ts, end_ts, presenter,
                             speaker, speaker_pos,
                             authors:        [ {name, insts:[int,...]} ],  # ordered
                             author_aliases: [ "loose name form", ... ],   # search only
                             institutions:   [ {n:int, name} ],            # RAW, numbered
                             institutions_may_dedup: bool,
                             abstract, status, withdrawn, first_author,
                             last_author, color, location, short_location} ]} ],
    "session_types": [ {id, label} ],   # id == color token the app filters on
    "talk_types":    [ {id, label} ],
    "maps": [ {building, floor, areas} ],  # OPTIONAL mapped venue floors,
                                        # for the Map view; a floor may add
                                        # {plan} to take its outlines from a
                                        # floor plan in data/ (see
                                        # _resolve_venue_maps)
    "affiliation_sources": [ ... ],     # ONE flat, de-duplicated list of RAW
                                        # affiliation strings (full address
                                        # lines, presider affiliations, and
                                        # institution names all pooled) that the
                                        # shortener learns short labels from.
  }

A talk belongs to the session it is listed under, and nothing in the JSON is
keyed: the ids the app uses are assigned here (see item_ids.py). On load the
talks are lifted into one flat list beside the sessions, which is the form the
rest of this builder — and the app — works on.

About a talk's `authors` / `institutions`:
  * `authors` is the ordered author list. Each author's `insts` holds the
    EXPLICIT institution numbers (the `n` values in `institutions`) they
    belong to; an empty list means "unknown / no structured affiliation".
  * `institutions` carries each institution's RAW long name plus its explicit
    number `n`; author `insts` reference those numbers (not list positions),
    so numbering need not be 1..N.
  * `author_aliases` are extra loose name forms (e.g. initials) kept ONLY so
    search can still match them; they are never displayed.
  * `institutions_may_dedup` tells the builder it MAY collapse duplicate
    institutions by canonical short name (renumbering as it goes). It's set
    when the institution list has no per-author index structure to protect
    (otherwise collapsing would break the author->institution references).

Run: just `python build_conference_app.py`.
"""

from __future__ import annotations

import base64
import html
import json
import math
import os
import re
import subprocess
import sys
import unicodedata
import zlib
from pathlib import Path

import item_ids
import title_case


SCRIPT_DIR      = Path(__file__).resolve().parent
INPUT_DATA_JSON = SCRIPT_DIR / "conference_data.json"
OUTPUT_HTML     = SCRIPT_DIR / "conference_app.html"

# App favicon: a serif "F" in white on a solid rounded tile. The F is a TRACED
# outline PATH (a hand-traced serif glyph), not a <text> element, because a
# favicon can't network-load a webfont, so text would silently fall back to
# whatever serif the viewer's machine has; a baked path renders identically
# everywhere with zero font dependency. The coordinates are already scaled (cap
# height 36px) and optically centered in the 64-box (the average of the ink
# centroid and bbox center sits at 32,32 — a top-heavy F needs that bias or it
# reads high). Shipped inline as an SVG data URI (see main()) so every build
# stays a single self-contained file; static across all conferences.
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#BF5700"/>'
    '<path fill="#fff" d="M19.30 51.10L19.31 49.25L23.74 48.58L23.74 17.55'
    'L19.31 16.99L19.53 15.10L47.01 15.10L47.36 24.25L45.67 24.24L42.71 17.55'
    'L29.28 17.55L29.28 31.54L36.35 31.54L38.37 26.08L40.39 26.08'
    'C39.70 29.50 39.87 37.03 40.39 39.72L38.53 39.72L36.36 34.28L29.28 34.28'
    'L29.28 48.58L35.38 49.25L35.35 51.10Z"/>'
    '</svg>'
)

# Sessions-list empty-session styling (build-time toggle). The Sessions list can
# mark talk-less (event/break) sessions in one of two ways:
#   False -> current look: expandable sessions get a disclosure CHEVRON and
#            talk-less ones get a small "leaf-dot" in the same gutter slot.
#   True  -> legacy look: NO disclosure chevron and NO leaf-dot; talk-less
#            sessions are marked with diagonal HATCHING instead, and the
#            per-time-header expand chevron is hidden too.
# It only flips a <body data-empty-style="hatch"> attribute the stylesheet keys
# on; the bubble gutter still toggles inline expand/collapse in either mode.
SESSIONS_EMPTY_HATCHING = True


# -----------------------------------------------------------------------------
# Wide/narrow (two-pane vs one-pane) breakpoint — THE SINGLE SOURCE OF TRUTH.
#
# Two-pane requires both enough horizontal room AND a landscape shape, so a
# wide-but-portrait device (e.g. a large tablet held upright, whose CSS width
# can still exceed the px floor) correctly stays one-pane. Note these are CSS
# pixels, independent of physical display density.
#
# CSS media queries cannot read custom properties, and this file is generated,
# so Python is the single point of definition: the constants below are
# templated into BOTH the stylesheet media queries and the JS isWide() matcher
# at build time. Change the breakpoint here and nowhere else; every consumer
# (one JS function + three media queries) is regenerated from these.
#   WIDE_MIN_PX  : px floor for the two-pane layout.
#   WIDE_QUERY   : full media condition for "wide" (two-pane).
#   NARROW_QUERY : its exact complement, for "narrow"-only rules.
# -----------------------------------------------------------------------------
WIDE_MIN_PX  = 900
WIDE_QUERY   = f"(min-width: {WIDE_MIN_PX}px) and (orientation: landscape)"
# Complement of WIDE_QUERY: below the px floor OR portrait. A media query has no
# clean "not (A and B)" form across the px boundary, so we spell out the
# De Morgan expansion explicitly as a comma (OR) list. The two clauses may
# overlap (a small portrait phone matches both); that's harmless.
NARROW_QUERY = (f"(max-width: {WIDE_MIN_PX - 0.02}px), "
                f"(orientation: portrait)")


# -----------------------------------------------------------------------------
# Minification of the EMITTED conference_app.html.
#
# When True, the builder strips comments (JS //, JS/CSS block, HTML <!-- -->)
# from the template before writing the output. The Python source — including
# the heavily-commented HTML_TEMPLATE string — is never touched; only the
# generated artifact is leaned out. Set False to emit the readable, debuggable
# HTML (every comment intact) for development.
#
# The strip runs on the TEMPLATE ONLY, before the conference JSON is spliced
# in, so arbitrary data (which may contain //, /*, <!--, or string/regex-like
# text) is never scanned by the comment remover. The JS pass is tokenizer-aware
# (it tracks string/template/regex literals) so comment markers living inside
# string or regex literals in the app code are preserved, not mistaken for
# comments. See minify_html() / _strip_js_comments().
# -----------------------------------------------------------------------------
MINIFY = True

# A second, deeper step, taken with MINIFY: the bodies of the template's
# <script> and <style> blocks go through a real JS/CSS minifier (the
# tdewolff-minify package), which drops whitespace, shortens syntax and renames
# LOCAL variables and parameters. Top-level names are kept, so whatever refers
# to one by name still finds it. Like the comment strip it is given the
# template only, never the conference data. The package is installed on first
# use, as the builders' other packages are; where it cannot be had (offline, or
# a system it publishes no ready-built file for) the step is skipped and the
# app is the comment-stripped one: complete, only larger. Set MINIFY_CODE False
# to keep the code's line structure (comments still stripped) when a page
# error needs reading. See minify_code() / _ensure_minifier().
MINIFY_CODE = True

# The newest JavaScript the minifier may WRITE, as a year. Left to itself it
# rewrites into the latest syntax it knows, which would quietly raise the
# oldest browser the app runs in.
MINIFY_JS_VERSION = 2018


# -----------------------------------------------------------------------------
# Compression of the embedded DATA blob.
#
# For large conferences the `const DATA = {...}` JSON literal dominates the
# file. When True, the builder emits DATA as a base64'd raw-DEFLATE payload
# plus its uncompressed byte length, and the app inflates it once at startup
# via a vendored synchronous tiny-inflate (raw DEFLATE) decompressor. JSON
# compresses extremely well (typically to 5-25% of original), so this is the
# dominant size win on big programs.
#
# Synchronous by design: the decode runs inside the `const DATA = ...`
# initializer, so DATA is ready before any other top-level code — the rest of
# startup (loadState, render, the boundary scheduler) is unchanged. The decode
# fires exactly ONCE per page load; afterward DATA is a plain in-memory object.
#
# We use tiny-inflate rather than the browser-native DecompressionStream
# because that API is async, which would force the whole startup path to become
# async for no real benefit on a one-time, few-millisecond decode. tiny-inflate
# is pure JS, synchronous, dependency-free once vendored, and works on any
# browser with no network (the app is fully offline-capable).
#
# Set False to emit the plain readable `const DATA = {...}` literal for
# debugging. See __decodeData / the vendored block in the template.
# -----------------------------------------------------------------------------
COMPRESS_DATA = True


# -----------------------------------------------------------------------------
# Per-talk paper embedding (the "_papers" variant).
#
# When the FCA_PAPERS_MODE env var is set, the builder reads each talk's
# `paper` field, resolves it under FCA_PAPERS_DATA_DIR (the conference's
# data/ directory), base64-encodes the file bytes, and bakes them into the
# HTML as `window.PAPERS = {"<talk_id>": {"mime": "…", "b64": "…"}, …}`.
# The app's talk-detail view then renders a document-icon button in the top
# bar that builds a Blob from the bytes and opens it in a new tab.
#
# Both env vars are set by make_app.py for the second of its two builds when
# the conference ships any per-talk papers; the normal build leaves them
# unset and PAPERS_MODE stays off (the standard single-output build).
# -----------------------------------------------------------------------------
PAPERS_MODE = bool(os.environ.get("FCA_PAPERS_MODE"))
PAPERS_DATA_DIR = (
    Path(os.environ["FCA_PAPERS_DATA_DIR"])
    if os.environ.get("FCA_PAPERS_DATA_DIR") else None)

# Where this conference's ids are remembered between builds (see item_ids.py).
# make_app.py sets it to ids.json in the conference's builder/ directory. Unset — this
# script run by itself — nothing is remembered and every id is derived afresh.
IDS_FILE = (
    Path(os.environ["FCA_IDS_FILE"])
    if os.environ.get("FCA_IDS_FILE") else None)

# The conference's data/ directory, which make_app.py names here. The one
# thing an ordinary build reads from it is a venue floor plan, when a floor of
# the venue map takes its outlines from one (see _resolve_venue_maps). Unset —
# this script run by itself — such a floor is left off the map.
DATA_DIR = (
    Path(os.environ["FCA_DATA_DIR"])
    if os.environ.get("FCA_DATA_DIR") else None)


# -----------------------------------------------------------------------------
# Vendored tiny-inflate decoder, spliced into the template only when
# COMPRESS_DATA is on. Kept as a constant (not a sidecar file) so the builder
# stays a single self-contained script with no missing-asset failure mode.
# -----------------------------------------------------------------------------
DECODER_BLOCK = r"""/*! tiny-inflate (raw DEFLATE decompressor) | MIT License | Copyright (c) 2015-present Devon Govett | https://github.com/foliojs/tiny-inflate
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
/* Wrapped in an IIFE so it exposes exactly one function and touches no globals.
   Used to inflate the compressed DATA blob at startup (see COMPRESS_DATA in the
   builder). Synchronous by design: keeps `const DATA` synchronous so the rest
   of startup (loadState, render, scheduler) runs unchanged. This descriptive
   comment is ordinary and gets stripped by minify; the /*! banner above is a
   preserved license comment and is kept. */
const __tinf_uncompress = (function () {
var TINF_OK = 0;
var TINF_DATA_ERROR = -3;

function Tree() {
  this.table = new Uint16Array(16);   /* table of code length counts */
  this.trans = new Uint16Array(288);  /* code -> symbol translation table */
}

function Data(source, dest) {
  this.source = source;
  this.sourceIndex = 0;
  this.tag = 0;
  this.bitcount = 0;
  
  this.dest = dest;
  this.destLen = 0;
  
  this.ltree = new Tree();  /* dynamic length/symbol tree */
  this.dtree = new Tree();  /* dynamic distance tree */
}

/* --------------------------------------------------- *
 * -- uninitialized global data (static structures) -- *
 * --------------------------------------------------- */

var sltree = new Tree();
var sdtree = new Tree();

/* extra bits and base tables for length codes */
var length_bits = new Uint8Array(30);
var length_base = new Uint16Array(30);

/* extra bits and base tables for distance codes */
var dist_bits = new Uint8Array(30);
var dist_base = new Uint16Array(30);

/* special ordering of code length codes */
var clcidx = new Uint8Array([
  16, 17, 18, 0, 8, 7, 9, 6,
  10, 5, 11, 4, 12, 3, 13, 2,
  14, 1, 15
]);

/* used by tinf_decode_trees, avoids allocations every call */
var code_tree = new Tree();
var lengths = new Uint8Array(288 + 32);

/* ----------------------- *
 * -- utility functions -- *
 * ----------------------- */

/* build extra bits and base tables */
function tinf_build_bits_base(bits, base, delta, first) {
  var i, sum;

  /* build bits table */
  for (i = 0; i < delta; ++i) bits[i] = 0;
  for (i = 0; i < 30 - delta; ++i) bits[i + delta] = i / delta | 0;

  /* build base table */
  for (sum = first, i = 0; i < 30; ++i) {
    base[i] = sum;
    sum += 1 << bits[i];
  }
}

/* build the fixed huffman trees */
function tinf_build_fixed_trees(lt, dt) {
  var i;

  /* build fixed length tree */
  for (i = 0; i < 7; ++i) lt.table[i] = 0;

  lt.table[7] = 24;
  lt.table[8] = 152;
  lt.table[9] = 112;

  for (i = 0; i < 24; ++i) lt.trans[i] = 256 + i;
  for (i = 0; i < 144; ++i) lt.trans[24 + i] = i;
  for (i = 0; i < 8; ++i) lt.trans[24 + 144 + i] = 280 + i;
  for (i = 0; i < 112; ++i) lt.trans[24 + 144 + 8 + i] = 144 + i;

  /* build fixed distance tree */
  for (i = 0; i < 5; ++i) dt.table[i] = 0;

  dt.table[5] = 32;

  for (i = 0; i < 32; ++i) dt.trans[i] = i;
}

/* given an array of code lengths, build a tree */
var offs = new Uint16Array(16);

function tinf_build_tree(t, lengths, off, num) {
  var i, sum;

  /* clear code length count table */
  for (i = 0; i < 16; ++i) t.table[i] = 0;

  /* scan symbol lengths, and sum code length counts */
  for (i = 0; i < num; ++i) t.table[lengths[off + i]]++;

  t.table[0] = 0;

  /* compute offset table for distribution sort */
  for (sum = 0, i = 0; i < 16; ++i) {
    offs[i] = sum;
    sum += t.table[i];
  }

  /* create code->symbol translation table (symbols sorted by code) */
  for (i = 0; i < num; ++i) {
    if (lengths[off + i]) t.trans[offs[lengths[off + i]]++] = i;
  }
}

/* ---------------------- *
 * -- decode functions -- *
 * ---------------------- */

/* get one bit from source stream */
function tinf_getbit(d) {
  /* check if tag is empty */
  if (!d.bitcount--) {
    /* load next tag */
    d.tag = d.source[d.sourceIndex++];
    d.bitcount = 7;
  }

  /* shift bit out of tag */
  var bit = d.tag & 1;
  d.tag >>>= 1;

  return bit;
}

/* read a num bit value from a stream and add base */
function tinf_read_bits(d, num, base) {
  if (!num)
    return base;

  while (d.bitcount < 24) {
    d.tag |= d.source[d.sourceIndex++] << d.bitcount;
    d.bitcount += 8;
  }

  var val = d.tag & (0xffff >>> (16 - num));
  d.tag >>>= num;
  d.bitcount -= num;
  return val + base;
}

/* given a data stream and a tree, decode a symbol */
function tinf_decode_symbol(d, t) {
  while (d.bitcount < 24) {
    d.tag |= d.source[d.sourceIndex++] << d.bitcount;
    d.bitcount += 8;
  }
  
  var sum = 0, cur = 0, len = 0;
  var tag = d.tag;

  /* get more bits while code value is above sum */
  do {
    cur = 2 * cur + (tag & 1);
    tag >>>= 1;
    ++len;

    sum += t.table[len];
    cur -= t.table[len];
  } while (cur >= 0);
  
  d.tag = tag;
  d.bitcount -= len;

  return t.trans[sum + cur];
}

/* given a data stream, decode dynamic trees from it */
function tinf_decode_trees(d, lt, dt) {
  var hlit, hdist, hclen;
  var i, num, length;

  /* get 5 bits HLIT (257-286) */
  hlit = tinf_read_bits(d, 5, 257);

  /* get 5 bits HDIST (1-32) */
  hdist = tinf_read_bits(d, 5, 1);

  /* get 4 bits HCLEN (4-19) */
  hclen = tinf_read_bits(d, 4, 4);

  for (i = 0; i < 19; ++i) lengths[i] = 0;

  /* read code lengths for code length alphabet */
  for (i = 0; i < hclen; ++i) {
    /* get 3 bits code length (0-7) */
    var clen = tinf_read_bits(d, 3, 0);
    lengths[clcidx[i]] = clen;
  }

  /* build code length tree */
  tinf_build_tree(code_tree, lengths, 0, 19);

  /* decode code lengths for the dynamic trees */
  for (num = 0; num < hlit + hdist;) {
    var sym = tinf_decode_symbol(d, code_tree);

    switch (sym) {
      case 16:
        /* copy previous code length 3-6 times (read 2 bits) */
        var prev = lengths[num - 1];
        for (length = tinf_read_bits(d, 2, 3); length; --length) {
          lengths[num++] = prev;
        }
        break;
      case 17:
        /* repeat code length 0 for 3-10 times (read 3 bits) */
        for (length = tinf_read_bits(d, 3, 3); length; --length) {
          lengths[num++] = 0;
        }
        break;
      case 18:
        /* repeat code length 0 for 11-138 times (read 7 bits) */
        for (length = tinf_read_bits(d, 7, 11); length; --length) {
          lengths[num++] = 0;
        }
        break;
      default:
        /* values 0-15 represent the actual code lengths */
        lengths[num++] = sym;
        break;
    }
  }

  /* build dynamic trees */
  tinf_build_tree(lt, lengths, 0, hlit);
  tinf_build_tree(dt, lengths, hlit, hdist);
}

/* ----------------------------- *
 * -- block inflate functions -- *
 * ----------------------------- */

/* given a stream and two trees, inflate a block of data */
function tinf_inflate_block_data(d, lt, dt) {
  while (1) {
    var sym = tinf_decode_symbol(d, lt);

    /* check for end of block */
    if (sym === 256) {
      return TINF_OK;
    }

    if (sym < 256) {
      d.dest[d.destLen++] = sym;
    } else {
      var length, dist, offs;
      var i;

      sym -= 257;

      /* possibly get more bits from length code */
      length = tinf_read_bits(d, length_bits[sym], length_base[sym]);

      dist = tinf_decode_symbol(d, dt);

      /* possibly get more bits from distance code */
      offs = d.destLen - tinf_read_bits(d, dist_bits[dist], dist_base[dist]);

      /* copy match */
      for (i = offs; i < offs + length; ++i) {
        d.dest[d.destLen++] = d.dest[i];
      }
    }
  }
}

/* inflate an uncompressed block of data */
function tinf_inflate_uncompressed_block(d) {
  var length, invlength;
  var i;
  
  /* unread from bitbuffer */
  while (d.bitcount > 8) {
    d.sourceIndex--;
    d.bitcount -= 8;
  }

  /* get length */
  length = d.source[d.sourceIndex + 1];
  length = 256 * length + d.source[d.sourceIndex];

  /* get one's complement of length */
  invlength = d.source[d.sourceIndex + 3];
  invlength = 256 * invlength + d.source[d.sourceIndex + 2];

  /* check length */
  if (length !== (~invlength & 0x0000ffff))
    return TINF_DATA_ERROR;

  d.sourceIndex += 4;

  /* copy block */
  for (i = length; i; --i)
    d.dest[d.destLen++] = d.source[d.sourceIndex++];

  /* make sure we start next block on a byte boundary */
  d.bitcount = 0;

  return TINF_OK;
}

/* inflate stream from source to dest */
function tinf_uncompress(source, dest) {
  var d = new Data(source, dest);
  var bfinal, btype, res;

  do {
    /* read final block flag */
    bfinal = tinf_getbit(d);

    /* read block type (2 bits) */
    btype = tinf_read_bits(d, 2, 0);

    /* decompress block */
    switch (btype) {
      case 0:
        /* decompress uncompressed block */
        res = tinf_inflate_uncompressed_block(d);
        break;
      case 1:
        /* decompress block with fixed huffman trees */
        res = tinf_inflate_block_data(d, sltree, sdtree);
        break;
      case 2:
        /* decompress block with dynamic huffman trees */
        tinf_decode_trees(d, d.ltree, d.dtree);
        res = tinf_inflate_block_data(d, d.ltree, d.dtree);
        break;
      default:
        res = TINF_DATA_ERROR;
    }

    if (res !== TINF_OK)
      throw new Error('Data error');

  } while (!bfinal);

  if (d.destLen < d.dest.length) {
    if (typeof d.dest.slice === 'function')
      return d.dest.slice(0, d.destLen);
    else
      return d.dest.subarray(0, d.destLen);
  }
  
  return d.dest;
}

/* -------------------- *
 * -- initialization -- *
 * -------------------- */

/* build fixed huffman trees */
tinf_build_fixed_trees(sltree, sdtree);

/* build extra bits and base tables */
tinf_build_bits_base(length_bits, length_base, 4, 3);
tinf_build_bits_base(dist_bits, dist_base, 2, 1);

/* fix a special case */
length_bits[28] = 0;
length_base[28] = 258;

return tinf_uncompress;

})();

/* Decode the embedded base64 raw-DEFLATE payload back into its JSON object.
   __origLen is the uncompressed byte length (emitted by the builder) so we can
   size the destination buffer that tiny-inflate fills. */
function __decodeData(b64, origLen) {
  const bin = atob(b64);
  const src = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) src[i] = bin.charCodeAt(i);
  const dest = new Uint8Array(origLen);
  __tinf_uncompress(src, dest);
  return JSON.parse(new TextDecoder("utf-8").decode(dest));
}
"""


# -----------------------------------------------------------------------------
# Load the clean data JSON.
# -----------------------------------------------------------------------------
def _load_data_json() -> dict:
    if not INPUT_DATA_JSON.exists():
        print(f"[error] Missing input file: {INPUT_DATA_JSON}")
        print("Run a processor first; it produces "
              f"{INPUT_DATA_JSON.name} next to itself.")
        sys.exit(1)
    with open(INPUT_DATA_JSON, encoding="utf-8") as f:
        data = json.load(f)
    if "talks" in data:
        print(f"[error] {INPUT_DATA_JSON.name} has a top-level \"talks\" list: "
              "it was written before talks were nested under their sessions.")
        print("Run the conference's processor again (make_app.py does so "
              "by itself; --force-process forces it).")
        sys.exit(1)
    return _flatten_program(data)


def _flatten_program(data: dict) -> dict:
    """Lift every session's `talks` into one flat `data["talks"]` list, in
    program order (sessions in order, each one's talks in order). Until
    _resolve_display_codes_and_ids turns the link into ids, a talk's `_session`
    names its session by that session's `_mark`, and its `_place` is where it
    stood in the program — numbers, so the link and each session's own order
    of talks hold however the two lists are sorted in between."""
    talks: list = []
    for mark, session in enumerate(data.get("sessions") or []):
        session["_mark"] = mark
        for talk in session.pop("talks", None) or []:
            talk["_session"] = mark
            talk["_place"] = len(talks)
            talks.append(talk)
    data["talks"] = talks
    return data


_DATA: dict = _load_data_json()


# -----------------------------------------------------------------------------
# Affiliation map: built on the fly by build_affiliation_map.py (kept as-is).
#
# That module's build(data) reads the JSON's source-agnostic
# "affiliation_sources" list directly — one flat, de-duplicated list of RAW
# affiliation strings this builder already holds — so we just hand the data
# through unchanged. No translation layer is needed.
# -----------------------------------------------------------------------------
def _load_affiliation_map() -> dict[str, str]:
    p = SCRIPT_DIR / "build_affiliation_map.py"
    if not p.exists():
        print(f"[affil] no {p.name} next to script — using heuristic only.")
        return {}
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_affiliation_map", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)               # type: ignore[union-attr]
        build_fn = getattr(mod, "build", None)
        if not callable(build_fn):
            print(f"[affil] {p.name} has no build() function; ignoring.")
            return {}
        m = build_fn(_DATA)
        if not isinstance(m, dict):
            print(f"[affil] {p.name}::build() returned {type(m).__name__}, "
                  "not a dict; ignoring.")
            return {}
        print(f"[affil] built {len(m):,} affiliation mappings via "
              f"{p.name} ({len(set(m.values())):,} unique short names).")
        return m
    except Exception as e:
        print(f"[affil] couldn't build map via {p.name}: {e}; "
              "using heuristic only.")
        return {}


AFFILIATION_TO_SHORT: dict[str, str] = _load_affiliation_map()


# -----------------------------------------------------------------------------
# Affiliation shortening — the one piece of content processing kept in the
# builder. Identical to the original short_affiliation()/helpers.
# -----------------------------------------------------------------------------
_KW = ("University", "Univ", "Institute", "Laboratory", "Lab",
       "School", "College", "Polytechnic", "Centre", "Center",
       "Academy", "National", "Foundation", "Corporation",
       "Hewlett", "Microsoft", "IBM", "Google", "Apple", "Intel",
       "Nokia", "Cisco", "Bell Labs", "Tech", "Hospital", "Naval",
       "AFRL", "NIST", "SLAC", "Argonne", "Lawrence", "Oak Ridge")


def short_affiliation(full: str) -> str:
    """Reduce a long affiliation string to a short canonical name. Tries the
    curated map first, then a keyword heuristic."""
    if not full:
        return ""
    # The map is keyed by the string as the processor wrote it, which may end
    # in a full stop ("... Co., Ltd."), so that is looked up first; the forms
    # with whitespace collapsed and trailing punctuation dropped follow.
    spaced = re.sub(r"\s+", " ", full).strip()
    norm = spaced.rstrip(" .,;")
    for key in (full.strip(), spaced, norm):
        canon = AFFILIATION_TO_SHORT.get(key)
        if canon:
            return canon
    parts = [p.strip(" .") for p in full.split(",") if p.strip(" .")]
    if not parts:
        return ""
    for p in parts:
        for k in _KW:
            if k.lower() in p.lower():
                return p
    return parts[0]


def short_presider_affiliations(affs: str) -> str:
    """Shorten + de-dup a (possibly semicolon-separated) presider affiliation
    string."""
    if not affs:
        return ""
    seen: set[str] = set()
    out: list[str] = []
    for piece in affs.split(";"):
        p = piece.strip()
        if not p:
            continue
        s = short_affiliation(p)
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return "; ".join(out)


def presider_short_aff_list(presider_field: str, affs: str) -> list[str]:
    """Return a per-presider list of canonical SHORT affiliations, aligned to
    the presider names (NOT de-duped), so the app can render
    'Name1 · Short1, Name2 · Short2'.

    `presider_field` is the '; '/' and '-joined names; `affs` is the parallel
    '; '-joined RAW affiliation string. We shorten each raw affiliation
    independently. The two lists are zipped positionally; if they differ in
    length (e.g. only one shared affiliation was recorded for several names),
    the shorter list governs and any names without a matching affiliation get
    an empty string. Malformed affiliations — empty, or a stray footnote-style
    marker like '(a)' that reduces to a single character — are dropped to ''
    so they don't render as bogus '· a' entries. Returns [] when there are no
    names."""
    names = [n.strip() for n in re.split(r";|&| and ", presider_field or "")
             if n.strip()]
    if not names:
        return []
    raw_affs = [a.strip() for a in (affs or "").split(";")]
    out: list[str] = []
    for i, _nm in enumerate(names):
        raw = raw_affs[i] if i < len(raw_affs) else ""
        # Skip raw affiliations that aren't actually informative (e.g. '(a)').
        if not raw or not _affiliation_is_usable(raw):
            out.append("")
            continue
        short = short_affiliation(raw)
        # The shortener can still yield a one-char remnant; guard again.
        out.append(short if _affiliation_is_usable(short) else "")
    return out


def _short_inst(inst: dict) -> str:
    """Shorten an institution to its canonical short name, consulting ALL of
    its long-form name variants. Variants come in two flavours: the display
    `name` (often a detailed, department-prefixed address) and any `alt_names`
    (cleaner institution-level forms a source pre-extracted). We try variants
    CLEANEST-FIRST — alt_names before the detailed display name — because the
    detailed form's leading clause is frequently a department ("School of …")
    that the heuristic shortener would otherwise surface instead of the parent
    institution. A curated-map hit on any variant always wins."""
    if not inst:
        return ""
    name = (inst.get("name") or "").strip()
    alts = [(a or "").strip() for a in (inst.get("alt_names") or [])
            if (a or "").strip()]
    # Cleanest-first order, de-duped.
    variants: list[str] = []
    for v in alts + ([name] if name else []):
        if v and v not in variants:
            variants.append(v)
    if not variants:
        return ""
    # 1. Curated map hit on any variant wins (exact, source-independent).
    for v in variants:
        spaced = re.sub(r"\s+", " ", v).strip()
        for key in (v, spaced, spaced.rstrip(" .,;")):   # as in short_affiliation
            mapped = AFFILIATION_TO_SHORT.get(key)
            if mapped:
                return mapped
    # 2. Heuristic: shorten the cleanest variant.
    return short_affiliation(variants[0])


def _inst_by_number(institutions: list, n):
    """Return the institution dict whose explicit number == n, else None."""
    if not institutions or n is None:
        return None
    for inst in institutions:
        if inst.get("n") == n:
            return inst
    return None


def _norm_name(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip(" *.").lower()


def _name_key(name: str) -> str:
    if not name:
        return ""
    s = re.sub(r"[*]", "", name).strip().rstrip(".")
    tokens = [t for t in re.split(r"\s+", s) if t]
    if not tokens:
        return ""
    first = tokens[0].rstrip(".")
    first_init = first[0].lower() if first else ""
    surname = tokens[-1].rstrip(".").lower() if len(tokens) > 1 else first.lower()
    return f"{first_init} {surname}" if first_init else surname


def _author_first_inst(author: dict, institutions: list):
    """The institution dict of the FIRST institution an author belongs to (by
    the author's first inst number), or None if none / doesn't resolve."""
    insts = author.get("insts") or []
    if not insts:
        return None
    return _inst_by_number(institutions, insts[0])


def _author_short_affs(author: dict, institutions: list) -> list:
    """All of an author's affiliations as SHORT canonical names, in the
    author's `insts` order, de-duplicated (an author can list two departments
    of the same institution, which shorten to the same name). Empty/unresolved
    entries are dropped."""
    out: list = []
    for n in (author.get("insts") or []):
        inst = _inst_by_number(institutions, n)
        if not inst:
            continue
        s = short_affiliation((inst.get("name") or "").strip())
        if s and s not in out:
            out.append(s)
    return out


def _person_short_aff_by_key(person: str, authors: list,
                             institutions: list, key_fn) -> str:
    """Resolve a person's short affiliation: find the matching author, take
    their first institution and shorten its DETAILED display name (so it
    matches the institution-row short label); fall back to the talk's first
    institution — preferring its cleaner variant — when no structured
    membership resolves."""
    if person and authors:
        target = key_fn(person)
        for a in authors:
            if key_fn(a.get("name", "")) == target:
                inst = _author_first_inst(a, institutions)
                if inst:
                    s = short_affiliation((inst.get("name") or "").strip())
                    if s:
                        return s
    if institutions:
        s = _short_inst(institutions[0])
        if s:
            return s
    return ""


def speaker_short_aff(speaker: str, authors: list, institutions: list) -> str:
    """Short affiliation to display for the speaker.

    Default is the speaker's FIRST affiliation (short canonical name). But when
    the speaker lists MULTIPLE affiliations and any of them coincides (by short
    name) with one of the LAST author's affiliations, prefer the speaker's first
    such shared affiliation instead. Rationale: a speaker who did the work at a
    PI's institution and has since moved often lists the new institution first;
    the shared affiliation is the one relevant to this talk's group.

    Falls back to the original first-affiliation behaviour (and ultimately the
    talk's first institution) whenever there's no multi-affiliation overlap.
    """
    if speaker and authors:
        target = _norm_name(speaker)
        spk = next((a for a in authors
                    if _norm_name(a.get("name", "")) == target), None)
        if spk is not None:
            spk_affs = _author_short_affs(spk, institutions)
            if len(spk_affs) > 1 and authors:
                last_affs = set(_author_short_affs(authors[-1], institutions))
                shared = next((s for s in spk_affs if s in last_affs), None)
                if shared:
                    return shared
            if spk_affs:
                return spk_affs[0]
    # No structured speaker membership resolved. WHEN the talk actually carries
    # structured author→institution links (some author has a non-empty `insts`)
    # AND the speaker is not themselves the last author, a speaker with no link
    # is meaningfully unaffiliated, so fall back to the LAST author's primary
    # affiliation — the senior/PI author anchors the group, a better guess than
    # the talk's first institution. But when NO author has structured links
    # (e.g. datasets that never populate `insts`), that emptiness is just
    # missing data, not a signal; and when the speaker IS the last author there
    # is no separate PI to defer to. In both those cases keep the original
    # behaviour (the talk's first institution), which for a first-author speaker
    # is right.
    has_structured = any(a.get("insts") for a in (authors or []))
    speaker_is_last = bool(
        speaker and authors
        and _norm_name(authors[-1].get("name", "")) == _norm_name(speaker))
    if has_structured and not speaker_is_last:
        fallback = last_author_short_aff(authors, institutions)
        if fallback:
            return fallback
    return _person_short_aff_by_key(speaker, authors, institutions, _norm_name)


def last_author_short_aff(authors: list, institutions: list) -> str:
    if authors:
        inst = _author_first_inst(authors[-1], institutions)
        if inst:
            s = short_affiliation((inst.get("name") or "").strip())
            if s:
                return s
    if institutions:
        s = _short_inst(institutions[-1])
        if s:
            return s
    return ""


# -----------------------------------------------------------------------------
# Presider-affiliation backfill helpers. The backfill counts SHORT
# affiliations, which requires the affiliation map, so it runs here in the
# builder rather than in the processor.
# -----------------------------------------------------------------------------
def _affiliation_is_usable(aff: str) -> bool:
    """Is a presider affiliation string actually informative? Unusable: empty,
    or a stray footnote-style marker (e.g. 'a', '(b)', '1') that carries fewer
    than two letters once punctuation, parentheses, digits and whitespace are
    stripped. A real affiliation always has at least a couple of letters."""
    if not aff:
        return False
    for piece in aff.split(";"):
        # Count only letters, so '(a)', '(b)', '1.', '-' etc. all reduce to a
        # length below the threshold while genuine names ('MIT', 'UVA') pass.
        letters = re.sub(r"[^A-Za-z]+", "", piece)
        if len(letters) >= 2:
            return True
    return False


def author_short_aff(author: str, authors: list, institutions: list) -> str:
    """Short affiliation for an arbitrary author (initials-robust surname
    match): structured membership first, then a lone single-institution
    fallback."""
    if not author:
        return ""
    if authors:
        target = _name_key(author)
        for a in authors:
            if _name_key(a.get("name", "")) == target:
                inst = _author_first_inst(a, institutions)
                if inst:
                    s = short_affiliation((inst.get("name") or "").strip())
                    if s:
                        return s
    if institutions and len(institutions) == 1:
        s = _short_inst(institutions[0])
        if s:
            return s
    return ""


# -----------------------------------------------------------------------------
# Enrich the clean data with affiliation short forms the app renders, then
# backfill missing presider affiliations from papers the presider authors.
# -----------------------------------------------------------------------------
def _strip_trailing_periods(title: str) -> str:
    """Trim trailing whitespace from a title, and remove a single trailing
    period if one remains. An ellipsis ("...") at the end is left intact,
    since that's intentional rather than a stray sentence-final period."""
    if not title:
        return title
    stripped = title.rstrip()
    if stripped.endswith("...") or not stripped.endswith("."):
        return stripped
    return stripped[:-1]


# =============================================================================
# Person-name normalization
# -----------------------------------------------------------------------------
# Upstream data occasionally carries authors/speakers/presiders in shapes that
# are clearly data-entry artifacts rather than the person's chosen spelling.
# Two repair patterns handle every real case we've seen across multiple
# source feeds:
#
#   1. ALL-CAPS letter-runs that should be Title-Cased. Triggered only when
#      the run has at least three letters AND contains a vowel (A/E/I/O/U/Y).
#      The vowel requirement keeps run-together initials like 'JDG', 'AG',
#      'AJ' as initials while still catching every real surname error
#      ('DIDIER', 'WANG', 'YANG', 'LYU', 'KIM', 'LIU' — all have vowels).
#      Hyphenated names are repaired per-piece, so 'LAURENT-PUIG' becomes
#      'Laurent-Puig'.
#
#   2. Lowercase first/last tokens that should start with a capital. So
#      'fatih atar' -> 'Fatih Atar', 'A. matsko' -> 'A. Matsko'. Lowercase
#      mid-name particles ('von', 'de', 'da', 'di', 'te', 'van', and the
#      French elisions "d'", "l'") are valid in the middle and stay.
#      Mid-name single-letter initials in '<letter>.' form are forced
#      upper, so 'k. c. joshi' becomes 'K. C. Joshi' rather than
#      'K. c. Joshi'.
#
# When normalizing an ALL-CAPS-source name, we also lowercase any known
# particle that got dragged into caps by the same artifact ('POINSINET DE
# SIVRY-HOULE' -> 'Poinsinet de Sivry-Houle', not '... DE ...').
#
# Inputs that don't look like person names are skipped: strings with more
# than six tokens (longest real authors we see are 6 tokens, e.g.
# 'A K M Sarwar Hossain Faysal') or any digits (real names don't carry
# digits; titles and footnote-marked entries do). This guards against
# upstream bugs that occasionally drop a title into the author_aliases
# search list.
# =============================================================================

# Mid-name particles that should remain lowercase even when they appear in
# the middle of an otherwise-CAPS name. Apostrophe particles ("d'", "l'") are
# handled separately because they include punctuation.
_NAME_PARTICLES = frozenset({
    "de", "da", "di", "du", "del", "della", "dei", "degli", "delle",
    "do", "dos", "das",
    "le", "la", "lo", "las", "los",
    "van", "von", "der", "den", "ter", "ten", "te", "zu",
    "af", "av", "al", "el", "bin", "ibn",
})

_VOWELS = frozenset("AEIOUYaeiouy")
_INITIAL_RE = re.compile(r"^[A-Za-z]\.$")
_PARTICLE_PREFIX_RE = re.compile(r"^[DdLl]'")


def _has_vowel(letters: str) -> bool:
    return any(c in _VOWELS for c in letters)


def _fix_allcaps_piece(piece: str) -> str:
    """Title-case a single hyphen-free piece if it's ALL CAPS AND at least
    three letters AND contains a vowel. The length+vowel test together
    keep legitimate initials runs (M, AB, JDG) from being lowercased, while
    every real surname error gets fixed."""
    letters = re.sub(r"[^A-Za-z]", "", piece)
    if len(letters) >= 3 and letters.isupper() and _has_vowel(letters):
        out, seen = [], False
        for ch in piece:
            if ch.isalpha():
                out.append(ch.upper() if not seen else ch.lower())
                seen = True
            else:
                out.append(ch)
        return "".join(out)
    return piece


def _fix_allcaps_token(token: str) -> str:
    """Apply the all-caps fix per hyphen-separated piece, so 'LAURENT-PUIG'
    becomes 'Laurent-Puig' and 'M.-S.' (initials) is left untouched."""
    return "-".join(_fix_allcaps_piece(p) for p in token.split("-"))


def _capitalize_first_alpha(token: str) -> str:
    """Capitalize the first alphabetic character in a token (in place). A
    leading non-letter (e.g. the apostrophe in "d'herbais") is preserved;
    only the first actual letter is touched, so the rest of the token's
    casing is kept intact."""
    for i, ch in enumerate(token):
        if ch.isalpha():
            if ch.islower():
                return token[:i] + ch.upper() + token[i + 1:]
            return token
    return token


def _looks_like_non_name(name: str) -> bool:
    """Defensive check for inputs that aren't human names — typically titles
    that have leaked into the author_aliases search list. Real names never
    have more than six tokens in our feeds, and never carry digits."""
    if any(c.isdigit() for c in name):
        return True
    if len(name.split()) > 6:
        return True
    return False


# Strong "this string is an institution, not a person" signal — used both to
# guard the Surname,Given flip below and by the build-time content lint.
_INSTITUTION_RE = re.compile(
    r"\b(?:Universit|Universidad|Università|Institut|Istituto|College|"
    r"Laborator|Laboratoire|Department|Dépt|Dept\b|Centre|Center|Ctr\.|"
    r"Complexe|Institute|Academy|Ecole|École|Politecnico|Politechnika|"
    r"GmbH|Ltd|Inc\.|Co\.,|Nanoscienze|Nanotecnologia|Photonique)\b")

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "phd", "md", "msc",
                  "bsc", "esq", "frs", "ph.d", "m.d"}


def _flip_last_first(name: str) -> str:
    """Flip a 'Surname, Given' name to 'Given Surname'. Deliberately
    conservative — fires ONLY in the unambiguous case: exactly one comma, a
    single-token surname before it, and a single-token given name after it (not
    a suffix, not an institution). So 'Doe, Jane' -> 'Jane Doe', but
    'Smith, Jr.', 'Doe, MIT', and ambiguous multi-token forms like
    'Lee Wei, Wesley Wong' / 'Francis, Chung-Ming Lau' are left untouched (the
    content lint flags those for the processor to resolve instead of guessing)."""
    m = re.match(r"^([A-Za-z][\w'’\-]*),\s+([A-Za-z][\w'’.\-]*)$", name.strip())
    if not m:
        return name
    surname, given = m.group(1), m.group(2).strip()
    if given.rstrip(".").lower() in _NAME_SUFFIXES:
        return name
    if _INSTITUTION_RE.search(given):
        return name
    return f"{given} {surname}"


def normalize_person_name(name: str) -> str:
    """Normalize a single human-name string per the rules described above.
    Idempotent. Returns the input unchanged when it carries no fixable
    artifacts (or doesn't look like a name)."""
    if not name:
        return name
    if _looks_like_non_name(name):
        return name
    name = _flip_last_first(name)
    # Any comma still present is a stray intra-name separator or a suffix
    # delimiter ("Paulo C. Dainese, Jr."), not a flippable Surname,Given form
    # (those are handled above) — drop it so the bubble byline never shows a
    # comma. Skip when the tail looks like an institution (a "Name, Univ. of X"
    # leak), which must not be merged into the name.
    if "," in name and not _INSTITUTION_RE.search(name):
        name = re.sub(r"\s*,\s*", " ", name).strip()
    tokens = name.split()
    if not tokens:
        return name

    # Snapshot the original casing of each token before any modification.
    # We need this to decide later whether a middle 'DE', 'VAN', etc. came
    # from an all-caps artifact (and should be lowered to 'de'/'van') or
    # came in already mixed-case as 'Van Thourhout', 'Da Ros', etc. — names
    # whose owners chose the capitalized form, which we must not change.
    def _is_allcaps_token(tok):
        letters = re.sub(r"[^A-Za-z]", "", tok)
        return len(letters) >= 2 and letters.isupper()

    caps_orig = [_is_allcaps_token(t) for t in tokens]

    # Rule 1: ALL-CAPS repair, every token.
    tokens = [_fix_allcaps_token(t) for t in tokens]

    # Rule 2a: first token must start with an uppercase letter, with one
    # exception: a French elision particle ("d'Aligny", "l'Estrange") that
    # is conventionally written with a lowercase leading letter regardless
    # of position.
    if not _PARTICLE_PREFIX_RE.match(tokens[0]):
        tokens[0] = _capitalize_first_alpha(tokens[0])

    # Rule 2b: last token, same logic. A last token like "d'Aligny" stays.
    if len(tokens) > 1 and not _PARTICLE_PREFIX_RE.match(tokens[-1]):
        tokens[-1] = _capitalize_first_alpha(tokens[-1])

    # Rule 3: middle tokens.
    #   * '<letter>.' is treated as an initial and forced upper, so a string
    #     like 'k. c. joshi' becomes 'K. C. Joshi' and 'Leticia d. Magalhaes'
    #     becomes 'Leticia D. Magalhaes'.
    #   * A known surname particle ('de', 'van', 'la', 'di' ...) is lowered
    #     ONLY when the original token was all-caps. That way 'POINSINET DE
    #     SIVRY-HOULE' -> 'Poinsinet de Sivry-Houle' but 'Dries Van
    #     Thourhout', 'Francesco Da Ros', 'Chris G. Van De Walle' (names
    #     whose owners use the capitalized form) are left untouched.
    for i in range(1, len(tokens) - 1):
        tok = tokens[i]
        if _INITIAL_RE.match(tok):
            tokens[i] = tok.upper()
        elif caps_orig[i] and tok.lower() in _NAME_PARTICLES:
            tokens[i] = tok.lower()

    return " ".join(tokens)


def normalize_names_in_data(data: dict) -> None:
    """Apply normalize_person_name across every name-bearing field in the
    data, in place. Touched fields:

        sessions[].presider                       (may carry '; ' / ' and '
                                                   separators between
                                                   co-presiders)
        talks[].speaker, .presenter,
               .first_author, .last_author
        talks[].authors[].name
        talks[].author_aliases[]                  (search-only loose forms)

    Other fields (titles, abstracts, affiliations, raw institution strings)
    are left untouched. Affiliations have their own all-caps tokens that are
    typically legitimate ('MIT', 'NIST', 'KAIST'), which is exactly why this
    normalization is scoped to person names."""
    n_changed = 0

    def fix(s):
        nonlocal n_changed
        if not s:
            return s
        out = normalize_person_name(s)
        if out != s:
            n_changed += 1
        return out

    def fix_multi(s):
        """Co-presider strings split on ';', '&', or ' and '; normalize each
        piece independently so 'JANE DOE and john smith' becomes
        'Jane Doe and John Smith' without losing the separator. Falls back
        to whole-string normalization when no separator is present."""
        if not s:
            return s
        parts = re.split(r"(\s*;\s*|\s+and\s+)", s)
        if len(parts) == 1:
            return fix(s)
        out_parts = []
        for i, p in enumerate(parts):
            # Even indices are names; odd indices are the matched separators.
            out_parts.append(fix(p) if i % 2 == 0 else p)
        return "".join(out_parts)

    for s in data.get("sessions", []) or []:
        if s.get("presider"):
            s["presider"] = fix_multi(s["presider"])

    for t in data.get("talks", []) or []:
        for f in ("speaker", "presenter", "first_author", "last_author"):
            if t.get(f):
                t[f] = fix(t[f])
        for a in t.get("authors", []) or []:
            if a.get("name"):
                a["name"] = fix(a["name"])
        aliases = t.get("author_aliases")
        if isinstance(aliases, list):
            t["author_aliases"] = [fix(x) for x in aliases]

    print(f"[names] normalized {n_changed} person-name field(s)")


# =============================================================================
# Inline-LaTeX -> Unicode for abstract bodies
# -----------------------------------------------------------------------------
# A few abstracts carry simple inline
# LaTeX, e.g. "$10^{10}$-fold", "Si$_3$N$_4$", "$\alpha_c = 0.138$". We render
# these as Unicode where a clean glyph exists and fall back to <sup>/<sub>
# tags otherwise; the app's abstract renderer un-escapes those tags.
# =============================================================================
_LATEX_SYMBOLS: dict[str, str] = {
    # lowercase Greek
    "alpha": "\u03b1", "beta": "\u03b2", "gamma": "\u03b3", "delta": "\u03b4",
    "epsilon": "\u03b5", "varepsilon": "\u03b5", "zeta": "\u03b6", "eta": "\u03b7",
    "theta": "\u03b8", "vartheta": "\u03d1", "iota": "\u03b9", "kappa": "\u03ba",
    "lambda": "\u03bb", "mu": "\u03bc", "nu": "\u03bd", "xi": "\u03be",
    "pi": "\u03c0", "varpi": "\u03d6", "rho": "\u03c1", "varrho": "\u03f1",
    "sigma": "\u03c3", "varsigma": "\u03c2", "tau": "\u03c4", "upsilon": "\u03c5",
    "phi": "\u03c6", "varphi": "\u03d5", "chi": "\u03c7", "psi": "\u03c8",
    "omega": "\u03c9",
    # uppercase Greek
    "Gamma": "\u0393", "Delta": "\u0394", "Theta": "\u0398", "Lambda": "\u039b",
    "Xi": "\u039e", "Pi": "\u03a0", "Sigma": "\u03a3", "Upsilon": "\u03a5",
    "Phi": "\u03a6", "Psi": "\u03a8", "Omega": "\u03a9",
    # operators / relations
    "times": "\u00d7", "cdot": "\u00b7", "div": "\u00f7", "pm": "\u00b1",
    "mp": "\u2213", "approx": "\u2248", "sim": "\u223c", "simeq": "\u2243",
    "propto": "\u221d", "neq": "\u2260", "ne": "\u2260", "leq": "\u2264",
    "le": "\u2264", "geq": "\u2265", "ge": "\u2265", "ll": "\u226a",
    "gg": "\u226b", "equiv": "\u2261", "infty": "\u221e", "partial": "\u2202",
    "nabla": "\u2207", "deg": "\u00b0", "degree": "\u00b0", "ast": "\u2217",
    "star": "\u2605", "circ": "\u2218", "bullet": "\u2022", "to": "\u2192",
    "rightarrow": "\u2192", "leftarrow": "\u2190", "Rightarrow": "\u21d2",
    "leftrightarrow": "\u2194", "langle": "\u27e8", "rangle": "\u27e9",
    "hbar": "\u210f", "ell": "\u2113", "angle": "\u2220", "perp": "\u22a5",
    "parallel": "\u2225", "sum": "\u2211", "prod": "\u220f", "int": "\u222b",
    "sqrt": "\u221a", "forall": "\u2200", "exists": "\u2203", "in": "\u2208",
    "notin": "\u2209", "subset": "\u2282", "supset": "\u2283", "cup": "\u222a",
    "cap": "\u2229", "emptyset": "\u2205", "dagger": "\u2020",
    "ddagger": "\u2021", "prime": "\u2032",
}

_LATEX_SPACING: dict[str, str] = {
    ",": "\u2009",
    ";": "\u2005", ":": "\u2005", " ": " ", "!": "", "quad": "\u2003",
    "qquad": "\u2003\u2003",
}

# LaTeX backslash-escaped literals: "\%" -> "%", "\&" -> "&", etc. These are
# characters that are special in LaTeX source and so get backslash-escaped to
# appear verbatim; we restore the plain character. Braces are intentionally
# NOT included here — inside math spans they're structural and stripped by
# _convert_math_span, so restoring them would be undone anyway.
_LATEX_ESCAPED_LITERALS = "%&#_$"

_SUP_GLYPHS: dict[str, str] = {
    "0": "\u2070", "1": "\u00b9", "2": "\u00b2", "3": "\u00b3", "4": "\u2074",
    "5": "\u2075", "6": "\u2076", "7": "\u2077", "8": "\u2078", "9": "\u2079",
    "+": "\u207a", "-": "\u207b", "=": "\u207c", "(": "\u207d", ")": "\u207e",
    "n": "\u207f", "i": "\u2071",
}
_SUB_GLYPHS: dict[str, str] = {
    "0": "\u2080", "1": "\u2081", "2": "\u2082", "3": "\u2083", "4": "\u2084",
    "5": "\u2085", "6": "\u2086", "7": "\u2087", "8": "\u2088", "9": "\u2089",
    "+": "\u208a", "-": "\u208b", "=": "\u208c", "(": "\u208d", ")": "\u208e",
}


def _script_run(body: str, kind: str) -> str:
    table = _SUP_GLYPHS if kind == "sup" else _SUB_GLYPHS
    if body and all(ch in table for ch in body):
        return "".join(table[ch] for ch in body)
    return f"<{kind}>{body}</{kind}>"


# LaTeX accent commands -> a combining diacritic we compose onto the following
# letter (so "\'e" / "\'{e}" / "{\'e}" all become the precomposed "é"). The
# symbol-form accents ("'", "`", "^", '"', "~", "=", ".") take a bare letter
# argument; the letter-form ones (\v, \u, \c, \H) always need braces, so the
# bare-argument pass deliberately excludes them to avoid eating "\value" etc.
_LATEX_ACCENTS: dict[str, str] = {
    "'": "́", "`": "̀", "^": "̂", '"': "̈",
    "~": "̃", "=": "̄", ".": "̇",
    "v": "̌", "u": "̆", "c": "̧", "H": "̋",
}
# Accents we accept in the BARE form ("\'e"): the common name diacritics only
# (acute, grave, circumflex, umlaut, tilde). The dot/macron/letter-form accents
# are deliberately excluded from the bare pass so an abbreviation-spacing "\. "
# or a stray "\=" can't be mis-read as an accent; they still work in the
# explicit braced forms ("\.{z}", "{\=a}").
_ACCENT_SYMBOLS = "'`^\"~"


def _apply_accent(acc: str, letter: str) -> str | None:
    comb = _LATEX_ACCENTS.get(acc)
    if not comb or len(letter) != 1 or not letter.isalpha():
        return None
    return unicodedata.normalize("NFC", letter + comb)


def _convert_latex_accents(s: str) -> str:
    r"""Turn LaTeX accent macros into precomposed Unicode letters. Handles the
    grouped form "{\'e}" (consuming the LaTeX grouping braces), the braced-arg
    form "\'{e}", and the bare form "\'e". A macro that doesn't resolve to a
    known accent+letter is left untouched."""
    if "\\" not in s:
        return s
    grp = "['`^\"~=.vucH]"
    # {\'e} / {\v{c}}  -> é / č   (grouping braces consumed)
    s = re.sub(r"\{\\(" + grp + r")\s*\{?([A-Za-z])\}?\}",
               lambda m: _apply_accent(m.group(1), m.group(2)) or m.group(0), s)
    # \'{e}  -> é
    s = re.sub(r"\\(" + grp + r")\{([A-Za-z])\}",
               lambda m: _apply_accent(m.group(1), m.group(2)) or m.group(0), s)
    # \'e  -> é   (common name accents only; letter must follow immediately so
    # an abbreviation-spacing "\. " can't be consumed as a dot accent)
    s = re.sub(r"\\([" + re.escape(_ACCENT_SYMBOLS) + r"])([A-Za-z])",
               lambda m: _apply_accent(m.group(1), m.group(2)) or m.group(0), s)
    return s


def _convert_textscripts(s: str) -> str:
    r"""Render LaTeX text-mode sub/superscripts "\textsubscript{..}" and
    "\textsuperscript{..}" as Unicode glyphs (or <sub>/<sup> when no clean glyph
    exists). Case-insensitive: some sources emit a capitalized "\Textsubscript",
    which would otherwise leak through verbatim."""
    if "\\" not in s:
        return s
    return re.sub(
        r"\\text(subscript|superscript)\{([^{}]*)\}",
        lambda m: _script_run(
            m.group(2), "sub" if m.group(1).lower() == "subscript" else "sup"),
        s, flags=re.IGNORECASE)


def _unescape_latex_literals(s: str) -> str:
    """Restore LaTeX backslash-escaped literals ("\\%" -> "%", "\\&" -> "&",
    ...). Must run BEFORE script/command conversion so an escaped underscore
    "\\_" isn't mistaken for a subscript operator."""
    return re.sub(r"\\([" + re.escape(_LATEX_ESCAPED_LITERALS) + r"])",
                  r"\1", s)


def _convert_latex_commands(s: str) -> str:
    s = re.sub(r"\\(?:mathrm|mathbf|mathit|text|mathsf|operatorname)\{([^{}]*)\}",
               r"\1", s)
    s = re.sub(r"\\(quad|qquad|[,;:! ])",
               lambda m: _LATEX_SPACING.get(m.group(1), ""), s)
    names = sorted(_LATEX_SYMBOLS, key=len, reverse=True)
    pat = re.compile(r"\\(" + "|".join(map(re.escape, names)) + r")(?![a-zA-Z])")
    return pat.sub(lambda m: _LATEX_SYMBOLS[m.group(1)], s)


def _convert_latex_scripts(s: str) -> str:
    s = re.sub(r"\^\{([^{}]*)\}", lambda m: _script_run(m.group(1), "sup"), s)
    s = re.sub(r"_\{([^{}]*)\}", lambda m: _script_run(m.group(1), "sub"), s)
    s = re.sub(r"\^(\\[a-zA-Z]+|[^\s{}])",
               lambda m: _script_run(m.group(1), "sup"), s)
    s = re.sub(r"_(\\[a-zA-Z]+|[^\s{}])",
               lambda m: _script_run(m.group(1), "sub"), s)
    return s


def _convert_math_span(expr: str) -> str:
    expr = _unescape_latex_literals(expr)
    # Accents and text-mode scripts must run BEFORE _convert_latex_scripts: an
    # accent like "\^o" would otherwise be mis-read by the "^" superscript rule,
    # and "\textsubscript{3}" is brace-delimited like a script argument.
    expr = _convert_latex_accents(expr)
    expr = _convert_textscripts(expr)
    expr = _convert_latex_scripts(expr)
    expr = _convert_latex_commands(expr)
    expr = expr.replace("~", "\u00a0")
    return expr.replace("{", "").replace("}", "")


def latex_to_unicode(text: str) -> str:
    """Convert simple inline LaTeX in ``text`` to Unicode / <sup> / <sub>."""
    if not text or ("$" not in text and "\\" not in text):
        return text
    text = re.sub(r"\$([^$]*)\$", lambda m: _convert_math_span(m.group(1)), text)
    if "\\" in text:
        text = _unescape_latex_literals(text)
        text = _convert_latex_accents(text)
        text = _convert_textscripts(text)
        text = _convert_latex_scripts(text)
        text = _convert_latex_commands(text)
    return text


# ---------------------------------------------------------------------------
# Institution-number normalization.
#
# Author `insts` reference institutions by their EXPLICIT number `n`, not by
# list position, and the source sometimes numbers institutions in an order that
# reads out of sequence down the author list (e.g. the first author points at
# institution 3). The renderer handles that fine, but the raw numbering is
# tidier — and friendlier to anything that reads the emitted JSON directly — if
# numbers appear in ascending first-appearance order: the first author's first
# affiliation is 1, the next newly seen one is 2, and so on.
#
# This renumber is a pure relabeling of pointers. It remaps BOTH `institutions`
# and every author's `insts` together, per talk, then verifies the set of
# institution *names* each author resolves to is unchanged. A talk that fails
# verification (e.g. a dangling reference or duplicate number) is left exactly
# as-is so the build never breaks on one malformed record.
def _author_inst_namesets(authors: list, institutions: list):
    """(per-author frozenset of institution names, number->name dict).

    Raises ValueError on a duplicate institution number or an author reference
    to a number with no matching institution — the two cases we refuse to guess
    through, so the caller can skip the talk untouched.
    """
    num_to_name: dict = {}
    for inst in institutions:
        n = inst.get("n")
        if n in num_to_name:
            raise ValueError(f"duplicate institution number {n!r}")
        num_to_name[n] = (inst.get("name") or "").strip()
    per_author = []
    for a in authors:
        names = set()
        for n in (a.get("insts") or []):
            if n not in num_to_name:
                raise ValueError(
                    f"author {a.get('name')!r} references institution "
                    f"number {n!r} with no matching institution")
            names.add(num_to_name[n])
        per_author.append(frozenset(names))
    return per_author, num_to_name


def _renumber_talk_insts(talk: dict) -> bool:
    """Renumber one talk's institutions into author first-appearance order,
    remapping author `insts` in lockstep. Returns True if numbering changed.

    Behavior-preserving and verified: commits only after confirming every
    author still resolves to the same set of institution names. Raises
    ValueError (leaving the talk untouched) if the talk can't be safely
    renumbered; the caller decides how to handle that.
    """
    authors = talk.get("authors") or []
    institutions = talk.get("institutions") or []
    if not institutions:
        return False

    before_sets, before_num_to_name = _author_inst_namesets(
        authors, institutions)
    old_numbers = [inst.get("n") for inst in institutions]

    # New order: institution numbers in the order first referenced reading down
    # the author list; any never-referenced institution is appended afterward in
    # its original list order so nothing is dropped.
    first_seen: list = []
    seen: set = set()
    for a in authors:
        for n in (a.get("insts") or []):
            if n not in seen:
                seen.add(n)
                first_seen.append(n)
    for inst in institutions:
        n = inst.get("n")
        if n not in seen:
            seen.add(n)
            first_seen.append(n)

    remap = {old: i + 1 for i, old in enumerate(first_seen)}
    if all(remap[old] == old for old in old_numbers):
        return False  # already in target order

    inst_by_old = {inst.get("n"): inst for inst in institutions}
    new_insts = []
    for old in first_seen:
        inst = dict(inst_by_old[old])
        inst["n"] = remap[old]
        new_insts.append(inst)
    new_authors = []
    for a in authors:
        a2 = dict(a)
        a2["insts"] = [remap[n] for n in (a.get("insts") or [])]
        new_authors.append(a2)

    # Verify behavior preservation before committing.
    after_sets, after_num_to_name = _author_inst_namesets(
        new_authors, new_insts)
    if after_sets != before_sets:
        raise ValueError("author->institution name sets changed during remap")
    if sorted(before_num_to_name.values()) != sorted(after_num_to_name.values()):
        raise ValueError("institution name multiset changed during remap")

    talk["institutions"] = new_insts
    talk["authors"] = new_authors
    return True


# =============================================================================
# Presentation normalization of session/talk titles and locations.
# -----------------------------------------------------------------------------
# These transforms were previously duplicated across individual conference
# processors. They are SOURCE-AGNOSTIC — they operate only on the final
# title/location strings — so they live here and run for every conference, and
# a new conference's processor need not reimplement any of them. All are
# idempotent (running them twice changes nothing).
# =============================================================================

# --- Safe title text hygiene -------------------------------------------------
def _normalize_title_text(s: str) -> str:
    """Strip text-extraction artifacts from a title: zero-width characters,
    zero-width RTL marks, NBSP, and collapsed runs of whitespace. Deliberately
    conservative — it does NOT stitch hyphen-split words or strip emphasis,
    because those are PDF-line-break repairs that only the parsing processor can
    apply safely (a universal hyphen-stitch would corrupt a legitimate suspended
    hyphen like 'mid- to long-term'). Idempotent."""
    if not s:
        return s
    s = s.replace("​", "").replace("‎", "").replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip()


# --- Micrometre units --------------------------------------------------------
# The micro sign rendered as Greek small mu (U+03BC) — the same character the
# HTML entity "&mu;" decodes to, so the entity path and this path agree.
_MICRON = "μ"

# A bare "um" used as the micrometre unit: a number (optionally decimal), an
# optional single space, then "um" at a word boundary. The leading-number
# requirement and the trailing word boundary keep ordinary words ("aluminum",
# "spectrum", "datum", "vacuum") and micro-compounds ("umol") untouched; only
# "<number>um" / "<number> um" is rewritten.
_MICRON_UNIT_RE = re.compile(r"(?<![A-Za-z])(\d+(?:\.\d+)?)( ?)um(?![A-Za-z])")


def _fix_micron_units(s: str) -> str:
    """Rewrite a bare micrometre unit ('9um', '2.1 um') to use μ ('9μm',
    '2.1 μm'), preserving any existing space. Conservative — see
    _MICRON_UNIT_RE."""
    if not s:
        return s
    return _MICRON_UNIT_RE.sub(rf"\1\2{_MICRON}m", s)


def _strip_stray_trailing_bracket(s: str) -> str:
    """Drop an angle bracket left dangling at the very END of a title (e.g.
    '…Modern Computing Pool<') — a common truncation/markup artifact. A real
    inequality keeps its operand ('>80%', 'M²<1.1'), so a TRAILING bare bracket
    has nothing to compare and is junk. Only the trailing position is touched;
    a leading '<5 nm…' is a legitimate inequality and is left alone."""
    if not s:
        return s
    return re.sub(r"\s*[<>]+\s*$", "", s).rstrip()


# --- Chemical-formula subscripts (centralized from a conference processor) ---
# All IUPAC element symbols (1- and 2-letter). Membership is case-sensitive at
# the call site (symbol must start uppercase, second letter lowercase).
_ELEMENT_SYMBOLS = {
    "H", "He", "Li", "Be", "B", "C", "N", "O", "F", "Ne", "Na", "Mg", "Al",
    "Si", "P", "S", "Cl", "Ar", "K", "Ca", "Sc", "Ti", "V", "Cr", "Mn", "Fe",
    "Co", "Ni", "Cu", "Zn", "Ga", "Ge", "As", "Se", "Br", "Kr", "Rb", "Sr",
    "Y", "Zr", "Nb", "Mo", "Tc", "Ru", "Rh", "Pd", "Ag", "Cd", "In", "Sn",
    "Sb", "Te", "I", "Xe", "Cs", "Ba", "La", "Ce", "Pr", "Nd", "Pm", "Sm",
    "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb", "Lu", "Hf", "Ta", "W",
    "Re", "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb", "Bi", "Po", "At", "Rn",
    "Fr", "Ra", "Ac", "Th", "Pa", "U", "Np", "Pu", "Am", "Cm", "Bk", "Cf",
    "Es", "Fm", "Md", "No", "Lr", "Rf", "Db", "Sg", "Bh", "Hs", "Mt", "Ds",
    "Rg", "Cn", "Nh", "Fl", "Mc", "Lv", "Ts", "Og",
}
_SUBSCRIPT_DIGITS = {str(d): chr(0x2080 + d) for d in range(10)}


def _to_subscript(digits: str) -> str:
    return "".join(_SUBSCRIPT_DIGITS.get(c, c) for c in digits)


def _is_formula_group_inner(inner: str) -> bool:
    """True if a parenthesised group's inner text looks like a chemical
    sub-formula: it has a letter and decomposes entirely into element symbols
    (plus digits, commas, spaces). So '(Zr,Ti)' qualifies but '(WITHDRAWN)',
    '(2PP)', '(over 3W)' and '(001)' do not. This is what keeps a parenthetical
    word from being mistaken for a formula subgroup."""
    if not re.search(r"[A-Za-z]", inner):
        return False
    if not re.fullmatch(r"[A-Za-z0-9, ]+", inner):
        return False
    for run in re.findall(r"[A-Za-z]+", inner):
        k = 0
        while k < len(run):
            if (k + 1 < len(run) and run[k].isupper() and run[k + 1].islower()
                    and run[k:k + 2] in _ELEMENT_SYMBOLS):
                k += 2
            elif run[k] in _ELEMENT_SYMBOLS:
                k += 1
            else:
                return False
    return True


def _parse_formula_unit(s: str, i: int) -> dict | None:
    """Parse ONE formula unit at s[i]: a parenthesised subgroup '(…)' (whose
    inner text must itself be element-only) or an element symbol, each
    optionally followed by a count. A count is a SINGLE digit 2–9 (real
    stoichiometric subscripts are small and never an explicit 1), sitting
    directly after the unit or across one stray space (the split-subscript
    artifact); it must not be part of a longer number, a decimal, or a range
    (so '120', 'Al0.35', 'Ca19' carry no count). Returns {kind,text,count,end}
    or None."""
    n = len(s)
    if i >= n:
        return None
    if s[i] == "(":
        j = s.find(")", i)
        if j == -1:
            return None
        if not _is_formula_group_inner(s[i + 1:j]):
            return None
        text = s[i:j + 1]
        end = j + 1
        kind = "group"
    else:
        sym = None
        if (i + 1 < n and s[i].isupper() and s[i + 1].islower()
                and s[i:i + 2] in _ELEMENT_SYMBOLS):
            sym = s[i:i + 2]
        elif s[i] in _ELEMENT_SYMBOLS:  # single-letter symbol (uppercase)
            sym = s[i]
        if sym is None:
            return None
        text = sym
        end = i + len(sym)
        kind = "elem"
    # Optional count: a lone digit 2–9, directly attached or across one space.
    k = end
    spaces = 0
    while k < n and s[k] == " ":
        k += 1
        spaces += 1
    count = ""
    if (spaces <= 1 and k < n and s[k] in "23456789"
            and (k + 1 >= n or (not s[k + 1].isdigit() and s[k + 1] != "."))):
        count = s[k]
        end = k + 1
    return {"kind": kind, "text": text, "count": count, "end": end}


def _try_parse_formula(s: str, start: int):
    """Greedily parse a run of formula units beginning at s[start]. Adjacent
    units always chain; a unit reached across a single space only chains when
    it carries its own count (so 'Si 3 N 4 Hybrid' stops before 'Hybrid').
    Returns (units, end_index) or None."""
    u = _parse_formula_unit(s, start)
    if not u:
        return None
    units = [u]
    end = u["end"]
    n = len(s)
    while end < n:
        if s[end] == " ":
            nu = _parse_formula_unit(s, end + 1)
            if nu and nu["count"]:
                units.append(nu)
                end = nu["end"]
                continue
            break
        nu = _parse_formula_unit(s, end)
        if nu:
            units.append(nu)
            end = nu["end"]
            continue
        break
    return units, end


def _subscriptize_formulas(title: str) -> str:
    """Rewrite chemical-formula subscripts in `title` as Unicode subscripts
    ('Si3N4' / 'Si 3 N 4' -> 'Si₃N₄'). Conservative by design so it does NOT
    mangle gene names ('MUC16'), strain codes ('C57BL/6'), ion charges
    ('Mn2+'), virus names ('SARS-CoV2' aside) or part numbers: a candidate
    formula must start at a token boundary, carry a real small count, not end
    in a charge sign, and not bleed into a following word."""
    if not title:
        return title
    out: list[str] = []
    i = 0
    n = len(title)
    while i < n:
        ch = title[i]
        # Only START a formula at a token boundary (not mid-word), so 'MUC16',
        # 'ROS2', 'GF45' — where an element letter sits inside a word — are left
        # alone.
        at_boundary = (i == 0) or (not title[i - 1].isalnum()) or (
            title[i - 1].islower() and ch.isupper())   # camelCase: 'OnSi3N4'
        if at_boundary and (ch == "(" or ch.isupper()):
            res = _try_parse_formula(title, i)
            if res:
                units, end = res
                has_count = any(u["count"] for u in units)
                n_elem = sum(1 for u in units if u["kind"] == "elem")
                has_two = any(u["kind"] == "elem" and len(u["text"]) == 2
                              for u in units)
                has_group = any(u["kind"] == "group" for u in units)
                # Reject a trailing charge ('Mn2+', 'Ho3+') or a formula that
                # bleeds straight into another word ('S3IM' -> S₃I + 'M').
                nxt = title[end] if end < n else ""
                tainted = nxt == "+" or nxt.isalpha()
                if (has_count and not tainted
                        and (has_two or has_group or n_elem >= 2)):
                    out.append("".join(
                        u["text"] + _to_subscript(u["count"]) for u in units))
                    i = end
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


# --- Location tidying (centralized from a conference processor) --------------
def _clean_location(loc: str) -> str:
    """Tidy a room/location string: collapse whitespace, collapse repeated
    parentheses, and balance a stray trailing ')' (a source occasionally
    mis-prints e.g. 'Room 155 (Upper Mezz))'). Idempotent."""
    if not loc:
        return loc
    loc = re.sub(r"\s+", " ", loc).strip()
    loc = re.sub(r"\){2,}", ")", loc)
    loc = re.sub(r"\({2,}", "(", loc)
    while loc.count(")") > loc.count("("):
        loc = re.sub(r"\s*\)\s*$", "", loc)
    return loc.strip()


def normalize_presentation(data: dict) -> None:
    """Run every source-agnostic title/location transform over the data, in
    place. Order matters: text hygiene first, then trailing-period strip, then
    chemical-formula subscripts, then ALL-CAPS recasing (which reads a corpus of
    the now-cleaned, normally-cased strings). Locations are tidied independently.
    """
    sessions = data.get("sessions", []) or []
    talks = data.get("talks", []) or []
    items = sessions + talks

    # 1. Decode HTML entities (e.g. "&mu;" -> μ), normalize bare micrometre
    #    units ("9um"/"2.1 um" -> "9μm"/"2.1 μm"), strip text-extraction
    #    artifacts, and trim a trailing period. html.unescape is a no-op on a
    #    title with no entities, so entity-free conferences are unaffected.
    for it in items:
        if it.get("title"):
            t = html.unescape(it["title"])
            t = _normalize_title_text(t)
            t = _fix_micron_units(t)
            t = _strip_stray_trailing_bracket(t)
            it["title"] = _strip_trailing_periods(t)

    # 1b. Render inline LaTeX residue a source occasionally leaves in a title —
    #     e.g. "\textsubscript{3}" -> "₃" or "{\'e}" -> "é". Most titles carry no
    #     backslash, so latex_to_unicode is a no-op for them; we only touch the
    #     rare title that has one. Any <sub>/<sup> tag the converter emits for a
    #     non-glyphable body is unwrapped to plain text, because titles render as
    #     text (not HTML) in the bubble and detail-header views.
    n_titletex = 0
    for it in items:
        t = it.get("title")
        if t and ("\\" in t or "$" in t):
            conv = re.sub(r"</?(?:sub|sup)>", "", latex_to_unicode(t))
            if conv != t:
                it["title"] = conv
                n_titletex += 1
    if n_titletex:
        print(f"[titles] rendered inline LaTeX in {n_titletex} title(s)")

    # 2. ALL-CAPS recasing. Learn acronym casing from the conference's own
    #    normally-cased text (any non-shouting title, session details, and
    #    institution names), then recase only the SHOUTING titles. The curated
    #    seed fills in acronyms the corpus never wrote in mixed case. Done BEFORE
    #    the formula pass so subscripting sees normally-cased text — otherwise a
    #    word like "OF 2" inside an all-caps title would parse as the formula
    #    O·F₂ ('O' and 'F' are element symbols).
    # The conference's own normally-cased text: every non-shouting title and
    # the session details (prose), and the institution names. The names carry
    # brand/product/company casings (e.g. "NanoSystems", "LioniX", "MDPI") that
    # may never appear mixed-case in a title, so excluding them would lose those
    # casings. They are kept apart from the prose so that a laboratory whose
    # all-capitals name is an ordinary word cannot outvote the prose's own use
    # of that word (see title_case.learn_acronyms).
    prose: list[str] = [
        it["title"] for it in items
        if it.get("title") and not title_case.is_allcaps_title(it["title"])]
    for s in sessions:
        if s.get("details"):
            prose.append(s["details"])
    names: list[str] = []
    for t in talks:
        for inst in t.get("institutions") or []:
            if inst.get("name"):
                names.append(inst["name"])
    # A conference may also supply its own acronyms to preserve, keyed
    # UPPERCASE -> canonical, via an optional top-level "acronyms" map in the
    # data. This covers acronym-only titles (e.g. single-word session/thrust
    # names) that never appear mixed-case in the corpus for learn_acronyms to
    # pick up. Data-supplied entries take precedence over learned/curated ones.
    data_acr = {str(k).upper(): str(v)
                for k, v in (data.get("acronyms") or {}).items()}
    acr = {**title_case.learn_acronyms(prose, names),
           **title_case.CURATED_ACRONYMS, **data_acr}
    n_recased = 0
    shouted: list[str] = []
    for it in items:
        ti = it.get("title")
        if ti and title_case.is_allcaps_title(ti):
            shouted.append(ti)
            recased = title_case.smart_title(ti, acr)
            if recased != ti:
                it["title"] = recased
                n_recased += 1
    if n_recased:
        print(f"[titles] recased {n_recased} ALL-CAPS title(s) "
              f"(learned {len(acr)} acronym(s))")
    # Where a missed acronym would be: short words that were Capitalized like
    # any other although the program never writes them as an ordinary word. A
    # curator who sees an acronym among them names it in the data's "acronyms".
    odd = title_case.unfamiliar_short_words(shouted, prose, acr)
    if odd:
        print(f"[titles] check: {len(odd)} short word(s) of ALL-CAPS titles are "
              f"not used as ordinary words elsewhere in the program. Any that "
              f"is an acronym belongs in the data's \"acronyms\": "
              + ", ".join(odd[:40]) + (", ..." if len(odd) > 40 else ""))

    # 3. Chemical-formula subscripts (a single chokepoint over all titles).
    n_formula = 0
    for it in items:
        t = it.get("title")
        if not t:
            continue
        fixed = _subscriptize_formulas(t)
        if fixed != t:
            it["title"] = fixed
            n_formula += 1
    if n_formula:
        print(f"[titles] rendered chemical-formula subscripts in "
              f"{n_formula} title(s)")

    # 4. Tidy room/location strings.
    for it in items:
        for f in ("location", "short_location"):
            if it.get(f):
                it[f] = _clean_location(it[f])


def _lint_content(data: dict) -> None:
    """Non-destructive build-time check: warn about likely-mangled text in the
    user-facing BUBBLE fields (title, byline first/last author + speaker,
    short_location) and in the author list, so problems surface in the build log
    during curation. NEVER mutates — the fix belongs in the conference's
    processor, where the author↔affiliation association still exists."""
    import collections
    ENT = re.compile(r"&(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#x[0-9a-fA-F]+);")
    CTRL = re.compile(r"[\r\n\t]")
    MOJI = re.compile(r"Ã[\x80-\xbf]|Â[°±©]|â€|ï¿½|�")
    hits = collections.Counter()
    samples = collections.defaultdict(list)

    def flag(cat: str, val: str) -> None:
        hits[cat] += 1
        if len(samples[cat]) < 3 and val not in samples[cat]:
            samples[cat].append(val)

    sessions = data.get("sessions", []) or []
    talks = data.get("talks", []) or []
    for it in sessions + talks:
        ti = it.get("title") or ""
        if ENT.search(ti):
            flag("title: residual HTML entity", ti)
        if CTRL.search(ti):
            flag("title: control char", ti)
        if MOJI.search(ti):
            flag("title: mojibake", ti)
        if re.search(r"[<>]\s*$", ti):
            flag("title: trailing angle bracket", ti)
        for fld in ("first_author", "last_author", "speaker", "presider"):
            v = it.get(fld) or ""
            if not v:
                continue
            if _INSTITUTION_RE.search(v):
                flag(f"{fld}: looks like an institution", v)
            if any(c.isdigit() for c in v):
                flag(f"{fld}: contains a digit", v)
            if ENT.search(v) or MOJI.search(v) or CTRL.search(v):
                flag(f"{fld}: garbled text", v)
            if "," in v and fld != "presider":
                flag(f"{fld}: contains a comma (Last,First or merged name?)", v)
        sl = it.get("short_location") or ""
        if ENT.search(sl) or CTRL.search(sl) or MOJI.search(sl):
            flag("short_location: garbled", sl)
        for a in it.get("authors") or []:
            nm = (a.get("name") or "").strip()
            if nm and _INSTITUTION_RE.search(nm):
                flag("authors[]: institution in author list", nm)

    total = sum(hits.values())
    if not total:
        print("[lint] bubble/author content: no likely-mangled fields detected")
        return
    print(f"[lint] {total} likely-mangled field(s) detected "
          "(NOT auto-fixed — correct these in the processor):")
    for cat in sorted(hits):
        print(f"[lint]   {hits[cat]:4d}  {cat}")
        for s in samples[cat]:
            print(f"[lint]            e.g. {s!r}")


def enrich_affiliations(data: dict) -> dict:
    sessions = data.get("sessions", [])
    talks = data.get("talks", [])

    # 0a. Normalize person names: fix ALL-CAPS tokens (longer than two
    #     letters) and lowercase first/last name tokens. Done before
    #     everything else so downstream affiliation matching, search
    #     aliases, and byline rendering all see the cleaned forms.
    normalize_names_in_data(data)

    # 0. Normalize presentation of titles and locations (text hygiene, trailing
    #    period strip, chemical-formula subscripts, ALL-CAPS recasing, location
    #    tidy). Centralized here so every conference gets it and no processor
    #    needs to reimplement it. Done before serialization so every place that
    #    renders a title (bubbles, detail headers, citations, search) gets the
    #    cleaned form.
    normalize_presentation(data)

    # Render any inline LaTeX in abstract bodies to Unicode / <sup>/<sub>.
    # The processors emit abstracts RAW; this is where that conversion now
    # lives so a different conference's processor needn't reimplement it.
    for t in talks:
        if t.get("abstract"):
            t["abstract"] = latex_to_unicode(t["abstract"])

    # 0b. Normalize institution numbering into author first-appearance order
    #     (first author's first affiliation -> 1, etc.). Runs before the step-1
    #     dedup so the two compose: renumber puts numbers in author order, then
    #     dedup (when institutions_may_dedup is set) collapses + renumbers 1..N
    #     over that already-ordered list. Each talk is remapped atomically and
    #     verified name-preserving; a talk that can't be safely renumbered is
    #     left untouched (its original numbering already renders correctly) and
    #     reported, so one malformed record never breaks the build.
    _renum_changed = 0
    _renum_skipped = 0
    for t in talks:
        try:
            if _renumber_talk_insts(t):
                _renum_changed += 1
        except ValueError as e:
            _renum_skipped += 1
            print(f"[insts] skipped {t.get('code') or t.get('title') or '<?>'}"
                  f": {e}")
    print(f"[insts] renumbered {_renum_changed} talk(s) into author order"
          + (f"; left {_renum_skipped} untouched (unsafe to renumber)"
             if _renum_skipped else ""))

    # 1. Talks: build inst_shorts (collapsing dup institutions by short name
    #    when allowed), speaker_aff, last_aff. `institutions` is the structured
    #    list [{n, name}]; `inst_shorts` runs parallel to it (the canonical
    #    short name per institution).
    for t in talks:
        authors = t.get("authors") or []
        institutions = t.get("institutions") or []

        # When the talk's institution list has no per-author index structure to
        # protect (institutions_may_dedup), collapse duplicates by canonical
        # short name and renumber 1..N. Otherwise leave numbering intact
        # (author `insts` reference exact numbers, so collapsing would break
        # those references).
        if t.get("institutions_may_dedup") and institutions:
            seen_short: set[str] = set()
            new_insts: list[dict] = []
            inst_shorts: list[str] = []
            n = 0
            for inst in institutions:
                body = (inst.get("name") or "").strip()
                short = short_affiliation(body)
                dedup_key = short or body
                if dedup_key in seen_short:
                    continue
                seen_short.add(dedup_key)
                n += 1
                new_insts.append({"n": n, "name": body,
                                  "alt_names": inst.get("alt_names") or []})
                inst_shorts.append(short)
            t["institutions"] = new_insts
            institutions = new_insts
            t["inst_shorts"] = inst_shorts
        else:
            t["inst_shorts"] = [
                short_affiliation((inst.get("name") or "").strip())
                for inst in institutions
            ]

        t["speaker_aff"] = speaker_short_aff(
            t.get("speaker", ""), authors, institutions)
        t["last_aff"] = last_author_short_aff(authors, institutions)

    # 2. Sessions: shorten the presider affiliations the scrape provided.
    #    `presider_aff_short` is the de-duped '; '-joined form (used for the
    #    single-presider bullet display and for searching). `presider_affs_short`
    #    is the per-presider list (aligned to names, NOT de-duped) used to render
    #    'Name1 (Short1), Name2 (Short2)' when there are multiple presiders.
    for s in sessions:
        s["presider_aff_short"] = short_presider_affiliations(
            s.get("presider_aff", ""))
        s["presider_affs_short"] = presider_short_aff_list(
            s.get("presider", ""), s.get("presider_aff", ""))

    # 3. Backfill presider affiliations from papers the presider authors.
    #    Build an author surname-key -> {short_aff: count} index across all
    #    talks, then for any session whose presider has no usable affiliation,
    #    assign the presider's most-common short affiliation (skipping ties).
    #    This backfill runs here in the builder, where the affiliation map is
    #    available.
    from collections import defaultdict
    author_aff_counts: dict[str, dict[str, int]] = defaultdict(
        lambda: defaultdict(int))
    for t in talks:
        authors = t.get("authors") or []
        institutions = t.get("institutions") or []
        if authors:
            names = [a.get("name", "").strip() for a in authors
                     if a.get("name", "").strip()]
        else:
            # No structured authors; fall back to the loose alias forms.
            names = [a.strip() for a in (t.get("author_aliases") or [])
                     if a.strip()]
        for nm in names:
            key = _name_key(nm)
            if not key:
                continue
            aff = author_short_aff(nm, authors, institutions)
            if aff:
                author_aff_counts[key][aff] += 1

    def _best_author_aff(name: str) -> str:
        counts = author_aff_counts.get(_name_key(name))
        if not counts:
            return ""
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if len(ranked) >= 2 and ranked[0][1] == ranked[1][1]:
            return ""  # tie -> ambiguous, don't guess
        return ranked[0][0]

    # 3a. Backfill missing TALK speaker affiliations from the same author index.
    #     A speaker can have no resolvable affiliation on one paper (their own
    #     institution wasn't listed) yet appear with a clear affiliation on other
    #     papers in the program — e.g. an invited speaker whose "Title coming
    #     soon" placeholder carries no institutions. When a talk's speaker_aff is
    #     empty, fill it with that speaker's most-common short affiliation across
    #     the conference (skipping ambiguous ties), exactly as for presiders.
    #     We set speaker_aff (the byline chip) AND, when the talk has no
    #     institution backing that speaker, inject a matching institution + link
    #     it to the speaker, so the affiliation also appears in the detail page's
    #     "Institutions" list (not just the byline).
    n_talk_aff_backfilled = 0
    for t in talks:
        if t.get("speaker_aff"):
            continue
        speaker = t.get("speaker", "")
        if not speaker:
            continue
        aff = _best_author_aff(speaker)
        if not aff:
            continue
        t["speaker_aff"] = aff
        n_talk_aff_backfilled += 1

        # Mirror it into the structured institution list so the detail page's
        # Institutions section shows it too. Only add when the speaker has no
        # institution of their own already (an empty/blank speaker membership);
        # find or create an institution whose short form equals the backfilled
        # affiliation, then point the speaker's author entry at it.
        authors = t.get("authors") or []
        institutions = t.get("institutions") or []
        inst_shorts = t.get("inst_shorts") or []
        spk_entry = next(
            (a for a in authors
             if _name_key(a.get("name", "")) == _name_key(speaker)), None)
        spk_has_inst = bool(spk_entry and spk_entry.get("insts"))
        if spk_has_inst:
            continue
        # Reuse an existing institution that already shortens to `aff`, else add.
        target_n = None
        for inst, short in zip(institutions, inst_shorts):
            if (short or "").strip() == aff:
                target_n = inst.get("n")
                break
        if target_n is None:
            existing_ns = [i.get("n") for i in institutions
                           if isinstance(i.get("n"), int)]
            target_n = (max(existing_ns) + 1) if existing_ns else 1
            institutions.append({"n": target_n, "name": aff, "alt_names": []})
            inst_shorts.append(aff)
            t["institutions"] = institutions
            t["inst_shorts"] = inst_shorts
        if spk_entry is not None:
            spk_entry["insts"] = [target_n]
    print(f"[affil]   talk speaker affiliations backfilled from other papers: "
          f"{n_talk_aff_backfilled}")

    n_backfilled = 0
    n_unresolved = 0
    for s in sessions:
        presider_field = s.get("presider", "")
        if not presider_field:
            continue
        names = [n.strip() for n in re.split(r";|&| and ", presider_field)
                 if n.strip()]
        if not names:
            continue
        # Backfill PER PRESIDER, not per session. A co-presided session can carry
        # one usable affiliation and one junk token (e.g. presider_aff
        # "a; Tufts University"): a whole-session usability gate would see the
        # usable half and skip it, leaving the junk presider permanently
        # mis-/un-attributed (and the junk token polluting the de-duped short
        # form). So we keep each presider's existing usable affiliation and only
        # backfill the slots that are missing or unusable, from that presider's
        # own papers. `presider_affs_short` was already computed (aligned to
        # `names`) from the raw scrape, so it is our per-slot starting point.
        cur = list(s.get("presider_affs_short") or [])
        per_name: list[str] = []       # aligned to names (NOT de-duped)
        changed = False
        for i, nm in enumerate(names):
            existing = cur[i] if i < len(cur) else ""
            if existing and _affiliation_is_usable(existing):
                per_name.append(existing)
                continue
            aff = _best_author_aff(nm)  # already a SHORT name (or "")
            if aff:
                per_name.append(aff)
                changed = True
            else:
                per_name.append("")
        if not changed:
            if not any(per_name):
                n_unresolved += 1
            continue
        found: list[str] = []          # de-duped, for the legacy joined fields
        seen: set[str] = set()
        for aff in per_name:
            if aff and aff not in seen:
                seen.add(aff)
                found.append(aff)
        joined = "; ".join(found)
        s["presider_aff"] = joined
        s["presider_aff_short"] = joined
        s["presider_affs_short"] = per_name
        n_backfilled += 1

    print(f"[affil]   presider affiliations backfilled from papers: "
          f"{n_backfilled} (still missing/invalid: {n_unresolved})")

    # ------------------------------------------------------------------ sort
    # The list views (renderTimeGrouped et al.) group items into time buckets
    # by walking the array and assuming chronological order — equal-time items
    # must already be adjacent, and a session/talk must not appear out of place
    # (e.g. an evening poster session emitted last in the array but starting
    # Tuesday). We do NOT rely on the processor to pre-sort; the builder sorts
    # here so any processor's output renders in the right order. Sort is stable
    # and by start_ts ascending; rows with a missing/empty start_ts sort last
    # while keeping their original relative order (a blank key would otherwise
    # sort before real timestamps).
    def _ts_key(x: dict) -> tuple[int, str]:
        ts = (x.get("start_ts") or "").strip()
        return (1, "") if not ts else (0, ts)

    data["sessions"] = sorted(sessions, key=_ts_key)
    data["talks"] = sorted(talks, key=_ts_key)

    _lint_content(data)
    return data


# =============================================================================
# HTML template + main
# =============================================================================
HTML_TEMPLATE = r"""<!DOCTYPE html>
<!--!
  =====================================================================
   THIS FILE IS A WEB APP.  IF YOU ARE READING THIS, IT WAS OPENED AS
   TEXT INSTEAD OF IN A BROWSER.
  =====================================================================

   The conference program is inside this one file. Open it in a full
   web browser, such as Chrome, Safari or Firefox, and it becomes
   the app. There is nothing to install, and no account needed.

   In a mobile browser, it may be easier to load the conference
   from the file opener page:

     https://burghoff.github.io/fine_conference_app/

   Your schedule and notes are saved in that browser, so keep
   opening the conference the same way on the same device.
  =====================================================================
-->
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<title>__CONFERENCE_NAME__</title>
<link rel="icon" type="image/svg+xml" href="__FAVICON_HREF__">
<script>
/* Before anything is drawn: mark that scripts run here, and watch for the
   app failing to start (see .start-note in the styles). Kept apart from the
   app's own script, and in the plainest syntax, so that it still runs where
   that script cannot even be read. */
(function () {
  var root = document.documentElement;
  root.className += " js";
  function failed() { if (!window.__fcaUp) root.className += " start-failed"; }
  window.addEventListener("error", failed);
  window.addEventListener("unhandledrejection", failed);
})();
</script>
<style>
:root {
  --fs: 1;            /* text-size multiplier; every font-size is calc(px * var(--fs)) */
  /* Space scale: tracks --fs when shrinking text, but never exceeds 1 when
     enlarging — so small text tightens the vertical bubble spacing, while
     large text keeps the default (compact) spacing since screen space is at
     a premium. Applied to bubble vertical padding + inter-bubble gaps. */
  --sp: min(var(--fs), 1);
  /* One shared corner radius for all rounded box/card/control surfaces, so
     they're consistent. --radius-base is the fixed value; --radius scales it
     with --sp (shrinks with small text, capped at default for large) for
     elements whose geometry scales. Fixed-size controls (the A−/A+ zoom
     buttons) use --radius-base directly so their corners match without
     scaling. Pills (999px), circles (50%), and tiny inline chips keep their
     own radii. */
  --radius-base: 8px;
  --radius: calc(var(--radius-base) * var(--sp));
  /* The geometry of a bubble, one variable per number, so that the tuning
     window (see TUNE_VARS and openTuner) can change each on a live page.
     Where they are used they are multiplied by --sp (lengths) or --fs (type
     sizes), like the plain numbers they replaced. */
  --g-sess-bar: 5px;      /* a session's colour bar */
  --g-talk-bar: 3px;      /* a talk's colour bar */
  --g-well: 20px;         /* the handle after a session's bar */
  --g-well-op: .24;       /* how strongly the handle is tinted */
  --g-arrow: 15px;        /* the handle's arrow */
  --g-arrow-op: .75;
  --g-sess-text: 29px;    /* from a session's bar to its text, with a handle */
  --g-text: 13px;         /* the same without a handle */
  --g-talk-text: 8px;     /* from a talk's bar to its text, in every list */
  --g-indent: 23px;       /* how far a talk under a session is moved right */
  --g-me-pad: 5px;        /* Me: from a time to its handle's edge, on either side */
  --g-pad-y: 11px;        /* from a bubble's top to its first line's capitals,
                             and from its last line's baseline to its bottom */
  --lh-title: 1.25;       /* line height of a bubble's title */
  --lh-sub: 1.35;         /* and of its second line */
  /* A usual font, in em, for where fitTextMetrics could not measure this
     system's: the height of a capital, and how far below the top of a line
     box as tall as the type the baseline is. */
  --cap: .72;
  --base: .9;
  --g-pad-r: 50px;        /* right padding, the room for the + */
  --g-gap: 5px;           /* between bubbles */
  /* The gaps around the day and time rows of a list. Each is the whole gap
     that shows, whatever --g-gap is (see .date-header and .time-header). */
  --g-gap-bubble-time: 4px;   /* a bubble to the time row after it */
  --g-gap-time-bubble: 3.5px; /* a time row to the bubble after it */
  --g-gap-date-time: 0.5px;  /* a day row to its first time row */
  --g-gap-bubble-date: 8px;  /* a bubble to the day row after it */
  --g-min-h: 44px;
  --g-plus: 36px;         /* the + circle */
  --g-plus-r: 6px;        /* from the + to the bubble's right edge */
  --g-ring: 1.5px;        /* the conflict rings */
  --g-ring-thin: 1px;     /* the ring on a "partial" or "implicit" circle */
  --g-sess-title: 14.5px;
  --g-me-arrow: 7px;      /* Me: from a session's time down to its arrow */
  --g-me-time: 11px;      /* Me: a session's or a talk's time */
  --g-title: 14px;
  --g-sub: 12px;          /* a bubble's second line */
  --g-sub-gap: 2px;       /* above the second line */
  --g-pill-r: 6px;        /* every pill's corners: Find's suggestions and kind tag */
  --g-top-h: 48px;        /* the top bar (its buttons are 36px) */
  --g-tuck: 14px;         /* how far the list reaches up under the top bar */
  --g-top-lift: 1.5px;    /* the top bar's title and buttons, above the bar's middle:
                             the band above the list is 45px tall, the bar's row 48px */
  --g-spine: 13.5px;      /* the connector, in from the bar's outer edge */
  --g-spine-detail: 11px; /* the same in a session's own view, whose head card has no handle */
  --g-spine-passing: 2.5px; /* the same on Me, for a connector that has a session alongside it */
  --g-chip-blur: 3.2px;   /* the page-coloured backing behind a label a connector passes: how far it is blurred */
  --g-chip-op: 1;         /* and how strongly it covers the line */
  --bg:        #f6f6f4;
  --surface:   #ffffff;
  --surface-2: #f0efeb;
  --text:      #131313;
  --muted:     #6f6e6a;
  --line:      rgba(0,0,0,.08);
  /* The hairline under a room or a name that can be tapped. */
  --link-line: rgba(19,19,19,.17);
  --accent:    #d6541c;
  --accent-soft: rgba(214,84,28,.12);
  --accent-faint: rgba(214,84,28,.45);
  /* Keyboard-selection ring — a cool blue kept deliberately distinct from the
     warm --accent used for the "partial" schedule ring. */
  --sel-ring: rgba(37,99,235,.70);
  --sel-soft: rgba(37,99,235,.10);
  --tile-overlay: rgba(246,246,244,.65);
  /* Chrome-bar heights scale with the text-size multiplier so their labels
     never clip as the text grows (and the bars tighten up as it shrinks).
     All layout math references these via calc(), so scaling the definitions
     here flows through to content padding and bottom offsets automatically.
     Base values: tab 58, top 48 (--g-top-h), controls 40, indicator 28.
     The list starts --tuck above the top bar's lower edge: the bar's own
     box is that much shorter, while its title and buttons stay where a
     full-height bar has them. */
  --tab-h:     calc(58px * var(--fs));
  --top-h:     calc(var(--g-top-h) * var(--fs));
  --tuck:      calc(var(--g-tuck) * var(--fs));
  --bot-h:     calc(40px * var(--fs));
  --ind-h:     calc(28px * var(--fs));
  --safe-top:    env(safe-area-inset-top, 0px);
  --safe-bottom: env(safe-area-inset-bottom, 0px);

  /* category colors: --fg = solid edge, --bg = bubble surface */
  --c-blue-fg:    #2563eb;  --c-blue-bg:    #e8efff;
  --c-violet-fg:  #7c3aed;  --c-violet-bg:  #efe9ff;
  --c-emerald-fg: #059669;  --c-emerald-bg: #def7ec;
  --c-amber-fg:   #c2750a;  --c-amber-bg:   #fdf0d6;
  --c-slate-fg:   #475569;  --c-slate-bg:   #e7eaee;
  --c-rose-fg:    #e11d48;  --c-rose-bg:    #ffe1e8;
  --c-teal-fg:    #0d9488;  --c-teal-bg:    #d6f3ef;
  --c-indigo-fg:  #4f46e5;  --c-indigo-bg:  #e6e4ff;
  --c-pink-fg:    #db2777;  --c-pink-bg:    #ffe4f1;
  --c-lime-fg:    #65a30d;  --c-lime-bg:    #ecfccb;
  --c-neutral-fg: #525252;  --c-neutral-bg: #ececea;
  --c-gold-fg:    #a16207;  --c-gold-bg:    #fef9c3;
  --c-orange-fg:  #ea580c;  --c-orange-bg:  #ffedd5;

  /* Me-schedule conflicts (see meConflictGroups): the red of the ring around
     a scheduled item that overlaps another, and of the connectors joining them. */
  --conflict-line: #e11d48;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg:        #111111;
    --surface:   #1c1c1d;
    --surface-2: #232326;
    --text:      #f0eee9;
    --muted:     #a0a09c;
    --line:      rgba(255,255,255,.08);
    --link-line: rgba(240,238,233,.19);
    --accent:    #ff8c5c;
    --accent-soft: rgba(255,140,92,.18);
    --accent-faint: rgba(255,140,92,.55);
    --sel-ring: rgba(96,165,250,.75);
    --sel-soft: rgba(96,165,250,.16);
    --tile-overlay: rgba(17,17,17,.55);

    --c-blue-bg:    #1a233d;
    --c-violet-bg:  #271f3e;
    --c-emerald-bg: #133024;
    --c-amber-bg:   #36280f;
    --c-slate-bg:   #232a33;
    --c-rose-bg:    #38161f;
    --c-teal-bg:    #102b27;
    --c-indigo-bg:  #1d1a3d;
    --c-pink-bg:    #371525;
    --c-lime-bg:    #1f2810;
    --c-neutral-bg: #2a2a2a;
    --c-gold-bg:    #3a3010;
    --c-orange-bg:  #3b1d0a;

    --conflict-line: #f43f5e;
  }
}

* { box-sizing: border-box; }

/* Slim, subtle, theme-aware scrollbars. Firefox uses the standard
   scrollbar-* properties; Chromium/WebKit use the ::-webkit-scrollbar
   pseudo-elements, whose default is chunky and high-contrast. Styling both
   keeps the two browsers looking the same. Colors come from the theme vars
   so this tracks light/dark automatically. */
/* The standard properties only where the pseudo-elements below are not
   understood: a browser that knows both lets the standard ones win, and they
   cannot set a width in pixels. */
@supports not selector(::-webkit-scrollbar) {
  * {
    scrollbar-width: thin;
    scrollbar-color: var(--muted) transparent;
  }
}
/* A styled scrollbar takes a column of its own beside the list (it does not
   float over it): 9px, of which the thumb is 5px. */
::-webkit-scrollbar {
  width: 9px;
  height: 9px;
}
::-webkit-scrollbar-track {
  background: transparent;
}
::-webkit-scrollbar-thumb {
  background: var(--muted);
  border-radius: 8px;
  /* A thumb is as long as the share of the list on screen: in a list
     hundreds of screens long, on a small phone, that is under a pixel and
     the thumb is not drawn at all. So it is never shorter than this: just
     enough to be seen (4px of it is the clear border below). */
  min-height: 14px;
  min-width: 14px;
  /* Transparent border + background-clip leaves breathing room around the
     thumb so it reads as a thin pill rather than a full-width bar. */
  border: 2px solid transparent;
  background-clip: padding-box;
}
::-webkit-scrollbar-thumb:hover {
  background: var(--text);
  background-clip: padding-box;
  border: 2px solid transparent;
}
/* Where a list's scrollbar takes a column of its own (html.sb-room for the
   main list, html.sb-room-me for the wide layout's Me pane; both set by
   noteScrollbarRoom), the list's right padding is trimmed to 3px, so the
   bubbles are as far from the right edge (3px + the 9px scrollbar) as from
   the left. */
html.sb-room #content { padding-right: 3px; }
html.sb-room-me #me-content { padding-right: 3px; }
::-webkit-scrollbar-corner {
  background: transparent;
}

html, body {
  margin: 0; padding: 0;
  background: var(--bg);
  color: var(--text);
  font: calc(15px * var(--fs))/1.35 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", system-ui, sans-serif;
  -webkit-font-smoothing: antialiased;
  -webkit-tap-highlight-color: transparent;
  overscroll-behavior: contain;
  /* Disable mobile browsers' automatic text-inflation heuristic. Without this,
     Firefox mobile rescales long flowing text blocks (notably the Talk-detail
     abstract + stacked author/institution copy) for "readability" while
     leaving short bubble titles alone — so Talk detail rendered at a different
     size than the rest of the app on Firefox mobile only (desktop has no text
     inflation, so it looked fine there). 100% pins text to the authored sizes
     across all engines. */
  -webkit-text-size-adjust: 100%;
  -moz-text-size-adjust: 100%;
  text-size-adjust: 100%;
}
/* Lock the document root itself. Putting overflow:hidden only on <body> wasn't
   enough: <html> remained the scrollable document, so a drag could pan the
   whole (correctly-833-tall) app up and down within a slightly taller visual
   viewport — the "drag the tab bar up, then back down" behavior, with a band
   of empty space appearing below the tab bar. Fixing the root height and
   hiding its overflow removes that document-level scroll entirely. */
html {
  height: 100%;
  overflow: hidden;
}
body {
  /* Pin the app shell to the viewport so the document has ZERO scrollable area
     and cannot be panned by a drag (only #content scrolls, internally).
     Pinning top AND bottom (not just top + a height) makes the body's height
     equal the viewport at INTEGER precision. This matters: --app-h is driven
     from visualViewport.height, which reports a FRACTIONAL value on some
     devices (e.g. 832.9166px) while the layout viewport is an integer 833 — so
     using it as the height left the body ~0.1–1px short, showing a thin strip
     of page background below the tab bar (the residual gap that "sometimes"
     closed as sub-pixel rounding shifted). top:0;bottom:0 sidesteps the
     fraction entirely. --app-h is retained only as a fallback height for
     engines where a fixed top+bottom doesn't resolve a height (rare). */
  position: fixed;
  top: 0; left: 0; right: 0; bottom: 0;
  /* top+bottom give an integer-precise height equal to the layout viewport
     (no fractional gap). --app-h, driven from min(visual, layout) viewport, is
     applied only as a max-height CAP: if the layout viewport ever exceeds the
     visible area (e.g. a Firefox toolbar state where the two diverge), this
     clamps the shell to the visible height so the bottom chrome can't fall
     below the fold. A cap can only shrink, never pad, so it cannot itself
     create a gap even though --app-h is fractional. */
  max-height: var(--app-h, 100dvh);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
button {
  background: none; border: none; color: inherit;
  font: inherit; padding: 0; cursor: pointer;
}

/* ── Top bar ───────────────────────────────────────────────────────── */
#topbar {
  flex: 0 0 auto;
  /* No built-in touch gestures on the chrome bars. They're just buttons; a
     touch-drag starting on a non-scrollable bar would otherwise fall through
     to the browser as a page pan and toggle Firefox-Android's address bar
     (the "drag from the tab/search bar makes it move" symptom). touch-action:
     none disables drag/pan interpretation here; taps/clicks are unaffected. */
  touch-action: none;
  height: calc(var(--top-h) - var(--tuck) + var(--safe-top));
  padding-top: var(--safe-top);
  background: rgb(246,246,244);
  /* The bar has no line under it: the list's topmost day row sits in the
     bar's lower part, and that row's own rule closes the top off. The one
     row keeps the bar's full height, so the title and the buttons hang
     below the shortened box, over the list's top edge. */
  grid-template-rows: calc(var(--top-h) - 2 * var(--g-top-lift));
  /* Three columns with EQUAL side tracks so the centered title sits at the
     true center of the bar regardless of what's in the side slots (the back
     button on the left, sync/copy controls on the right). A plain flexbox
     mis-centers the title whenever the two sides differ in width — e.g. on
     the Sessions list where the left back-button is hidden but the right
     slot still reserves space. */
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  z-index: 30;
}
@media (prefers-color-scheme: dark) {
  #topbar { background: rgb(17,17,17); }
}
/* All five top-bar children are explicitly pinned to row 1. Back and the left
   slot share column 1 (mutually exclusive); the clock and the right extras share
   column 3. Without the explicit grid-row, two items targeting the same column
   with auto rows get pushed onto separate implicit rows — which silently grew
   the bar to two rows and dropped the title below its center. */
#back-btn {
  height: calc(var(--top-h) - 2 * var(--g-top-lift)); padding: 0 14px;
  font-size: calc(15px * var(--fs)); color: var(--accent);
  display: flex; align-items: center; gap: 2px;
  grid-column: 1; grid-row: 1;
  justify-self: start;
  align-self: baseline;
}
#back-btn[hidden] { display: none; }
/* Back and the title beside it stand on one baseline. Back fills the row and
   centres its own text, which fixes the baseline; the title is then set on
   it. Centring each in the row instead left the two a fraction of a pixel
   apart, by an amount that changed with the font and the type size. */
#back-btn:not([hidden]) ~ #page-title { align-self: baseline; }
/* Left-side top-bar slot, sharing column 1 with the (mutually exclusive) Back
   button. Holds the Sessions list's Expand-/Collapse-all control, which used to
   live on the right (see renderTopbarExtras). Empty on every other view. */
#topbar-left {
  grid-column: 1; grid-row: 1;
  justify-self: start;
  display: flex; align-items: center;
  padding-left: 8px;
}
/* On the Sessions and Talks lists the top bar says which day and time the
   list is at (setBarDayTime, from updateStickyHeaders): the day and time of
   the topmost rows, with the time's expand control. The list's own day and
   time rows scroll away under the bar instead of staying at its top, and its
   leading pair is drawn above the list's start (--lead-pull), so the first
   bubble begins at the height of the rule the day rows used to draw there. */
.bar-dt {
  grid-column: 1; grid-row: 1;
  justify-self: start; align-self: center;
  display: none; flex-direction: column; justify-content: center;
  min-width: 0; max-width: 100%; overflow: hidden;
  /* The lists' own side padding: the text starts at the bubbles' left edge. */
  padding-left: calc(12px * var(--sp));
  color: var(--muted); white-space: nowrap; line-height: 1.2;
}
body[data-active-tab="sessions"][data-active-view="list"] .bar-dt,
body[data-active-tab="talks"][data-active-view="list"] .bar-dt,
body[data-active-tab="me"][data-active-view="schedule"] .bar-dt,
#me-pane-dt { display: flex; }
.bar-dt .tb-date {
  font-size: calc(13px * var(--fs)); font-weight: 700; letter-spacing: .01em;
  overflow: hidden; text-overflow: ellipsis;
}
.bar-dt .tb-time {
  font-size: calc(11px * var(--fs)); font-weight: 600;
  display: flex; align-items: center; gap: 6px; margin-top: 2px;
}
.bar-dt .tb-toggle {
  flex: 0 0 auto;
  display: inline-flex; align-items: center; justify-content: center;
  width: calc(18px * var(--fs)); height: calc(18px * var(--fs));
  margin: calc(-3px * var(--fs)) -3px calc(-3px * var(--fs)) -2px;
  border-radius: 4px;
  color: var(--muted);
  font-size: calc(13px * var(--fs));
}
.bar-dt .tb-toggle[hidden] { display: none; }
.bar-dt .tb-toggle svg { width: 1em; height: 1em; }
.bar-dt .tb-toggle:active { background: var(--accent-soft); }
@media (hover: hover) {
  .bar-dt .tb-toggle:hover { color: var(--accent); }
}
.bar-dt .tb-toggle.disabled { opacity: .28; cursor: default; pointer-events: none; }
body[data-active-tab="sessions"][data-active-view="list"] #content,
body[data-active-tab="talks"][data-active-view="list"] #content,
body[data-active-tab="me"][data-active-view="schedule"] #content {
  margin-top: var(--day-rule, calc(2.5px + 8.75px * var(--fs)));
  padding-top: 0;
}
#page-title {
  margin: 0; padding: 0 8px;
  font-size: calc(16px * var(--fs)); font-weight: 600; letter-spacing: .01em;
  text-align: center;
  grid-column: 2; grid-row: 1;
}
/* Green "pinned clock" readout shown next to the page title whenever a NOW /
   FAST testing directive has overridden the app's notion of "now" (see
   updateNowClock). Sits at the inner edge of the right grid track so it reads
   as sitting just to the right of the centered title; the true-centered title
   itself is left untouched. Hidden (and empty) under the real wall clock. */
#now-clock {
  grid-column: 3; grid-row: 1;
  justify-self: start;
  align-self: center;
  padding-left: 10px;
  font-size: calc(13px * var(--fs));
  font-weight: 600;
  color: #15a34a;
  white-space: nowrap;
  pointer-events: none;
}
#now-clock[hidden] { display: none; }
@media (prefers-color-scheme: dark) {
  #now-clock { color: #4ade80; }
}
#topbar-extra {
  grid-column: 3; grid-row: 1;
  display: flex; align-items: center;
  padding-right: 8px;
  justify-self: end;
  gap: 4px;
}
.icon-btn {
  height: 36px; min-width: 36px; padding: 0 8px;
  border-radius: var(--radius);
  font-size: calc(18px * var(--fs));
  color: var(--accent);
  display: inline-flex; align-items: center; justify-content: center;
}
.icon-btn:active { background: var(--accent-soft); }
/* The Sessions list's Expand all / Collapse all stands over the list's column
   of + buttons: as wide as a +, and as far in from the bar's right edge.
   --plus-edge-r (noteScrollbarRoom) is that distance read off a + itself, to
   the fraction of a pixel: a phone snaps the scrollbar's width to its own
   screen pixels, so sums of whole-pixel widths can be half a pixel out.
   Until a + has been measured, it is worked out from --list-inset-r, the
   bubbles' distance from that edge (the scrollbar, where it takes room, plus
   the list's right padding). The 8px is #topbar-extra's own padding. */
.icon-btn.over-plus {
  width: calc(var(--g-plus) * var(--sp)); min-width: 0; padding: 0;
  margin-right: calc(var(--plus-edge-r,
    calc(var(--list-inset-r, 12px) + var(--g-plus-r) * var(--sp))) - 8px);
}
/* While items are selected by a hold (see pickStart), the bar says how many
   where its title is: an x and "2 selected", which lets them all go when
   pressed. The menu of what can be done to them is in the right corner.
   The title is out of sight for as long, but keeps its place and its
   width, so nothing else in the bar moves. */
#topbar-pick {
  grid-column: 2; grid-row: 1;
  justify-self: center; align-self: center;
  display: flex;
}
body.picking #page-title { visibility: hidden; }
.icon-btn.pick-x { gap: 6px; padding: 0 8px; white-space: nowrap; }
/* The dots are small marks for their box: drawn larger than the bar's other icons. */
.icon-btn.pick-dots { font-size: calc(23px * var(--fs)); }
.icon-btn.pick-x .pick-n {
  color: var(--text);
  font-size: calc(16px * var(--fs)); font-weight: 600; letter-spacing: .01em;
  font-variant-numeric: tabular-nums;
}

/* ── Content ───────────────────────────────────────────────────────── */
#content {
  position: relative;
  /* The flexing middle of the app-shell column: it takes all space between the
     top bar and the bottom chrome and is the ONLY scrolling element (narrow
     layout). flex-basis:0 + flex-grow:1 lets it fill the leftover height;
     min-height:0 is required so a flex item is allowed to shrink below its
     content size and scroll internally instead of overflowing the column. */
  flex: 1 1 0;
  min-height: 0;
  /* overflow-y:scroll (not auto) so #content is ALWAYS a scroll container even
     when its content is shorter than the viewport — e.g. a short talk-detail
     page. With `auto`, a short page makes #content non-scrollable, so a swipe
     falls through to the document and Firefox treats it as a page gesture that
     toggles its toolbar (the "list pages don't move, detail pages do" symptom:
     long lists scroll #content and absorb the gesture; short details don't).
     overscroll-behavior:contain keeps the scroll chain from propagating past
     #content to the page in either direction. Together these keep every swipe
     inside #content, so the browser chrome isn't engaged by content scrolling. */
  overflow-y: scroll;
  overflow-x: hidden;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
  /* Left/right gutter is whitespace — shrink it with small text (--sp),
     capped at default for large text. Top/bottom stay fixed. */
  padding: 8px calc(12px * var(--sp)) 24px;
}

/* SVG overlay for the connector trees — the Me-tab session→talk tree
   (#me-connectors), the Session-detail elbows (#session-connectors), and
   the Sessions-list inline-expansion elbows (#session-list-connectors).
   Sits BEHIND the bubbles and headers (z-index 0). Bubbles have solid
   backgrounds and paint above; time/date headers are normal-flow so they
   also paint above. The .th-text chip below dims+blurs the line where it
   passes behind a time indicator.

   CRITICAL: this MUST be position:absolute. The SVG is inserted as the
   first child of #content; without absolute positioning it would sit in
   normal flow and push the header + talks down below it, stranding the
   lines in the empty space at the top. */
#me-connectors,
#session-connectors,
#session-list-connectors {
  position: absolute;
  top: 0; left: 0;
  /* Do NOT use inset:0 / right:0 / bottom:0 here. The SVG carries explicit
     width/height attributes equal to the container's full scrollHeight,
     and its viewBox maps 0..scrollHeight 1:1 onto that. If we also pinned
     right/bottom to 0, the used height would collapse to the VISIBLE
     padding-box height while the viewBox still spanned the full content —
     scaling/shifting every drawn coordinate (this is what pushed the blur
     fade-chips off their time labels). Anchoring only top-left keeps the
     SVG at native size so content-space coords land exactly. */
  pointer-events: none;
  z-index: 0;
  overflow: visible;
}
/* The Me schedule's conflict connectors run down the RIGHT of the list, so
   their overlay is anchored top-right instead (and is only a narrow strip):
   it then follows the list's right edge, and with it the bubbles, whenever
   the list changes width. Same caveat as above — one horizontal and one
   vertical anchor only, never both of a pair. */
#me-conflict-connectors {
  position: absolute;
  top: 0; right: 0;
  pointer-events: none;
  z-index: 0;
  overflow: visible;
}

/* Day headers and section headings (.section-title) share one look: the
   text as written, in sentence case, a size above the time headers. */
/* The gaps around a day or time row are the row's own margins. A bubble next
   to it has a margin too (--g-gap), and the two collapse into the larger, so
   each margin here is written to make the gap come out as its variable says,
   above or below --g-gap alike: the variable less --g-gap, which pulls the
   bubble's margin in when that is negative, and --g-gap added back (the
   clamp) once the variable is the larger of the two. */
.date-header {
  margin: calc(var(--g-gap-bubble-date) - var(--g-gap) * var(--sp)
               + clamp(0px, (var(--g-gap-bubble-date) - var(--g-gap) * var(--sp)) * 1000, var(--g-gap) * var(--sp)))
          2px var(--g-gap-date-time);
  font-size: calc(13px * var(--fs)); font-weight: 700;
  letter-spacing: .01em;
  color: var(--muted);
  display: flex; align-items: center; gap: 8px;
}
/* A rule from the day's name to the right edge. Under the
   top bar, which has no line of its own, the topmost day's rule is what the
   bar's buttons stand on. */
.date-header::after {
  content: ""; flex: 1; height: 1px; background: var(--line);
}
.date-header:first-child { margin-top: 4px; }
/* The connector overlay SVG is inserted as the container's first child so
   it paints behind the content. That demotes the first .date-header from
   :first-child, which would otherwise revert its margin-top from 4px to
   14px — shifting ALL schedule content down 10px AFTER the connector
   geometry was measured, leaving every spine and fade-chip ~10px above its
   target. Keep the small top margin when the SVG precedes the header. */
#me-connectors + .date-header,
#session-connectors + .date-header,
#session-list-connectors + .date-header { margin-top: 4px; }
/* A day row's first time row sits right under it: the day row's own bottom
   margin is the whole gap (the same gap the two keep while stuck at the top). */
.date-header + .time-header { margin-top: 0; }

.time-header {
  margin: calc((var(--g-gap-bubble-time) - var(--g-gap)) * var(--sp)
               + clamp(0px, (var(--g-gap-bubble-time) - var(--g-gap)) * var(--sp) * 1000, var(--g-gap) * var(--sp)))
          2px
          calc((var(--g-gap-time-bubble) - var(--g-gap)) * var(--sp)
               + clamp(0px, (var(--g-gap-time-bubble) - var(--g-gap)) * var(--sp) * 1000, var(--g-gap) * var(--sp)));
  font-size: calc(11px * var(--fs)); font-weight: 600;
  color: var(--muted);
  display: flex; align-items: baseline; gap: 6px;
}
/* A time row has no rule of its own: the day row above it carries the one
   rule (see .date-header::after), and two stacked rules crowd the top. */
/* The connector spine that passes behind a time-header is faded by a
   blurred page-colored rect painted inside the SVG overlay (see
   addFadeChip / drawMeConnectors). The SVG is position:absolute z-index:0,
   so it paints ABOVE static content; to keep the LABEL TEXT crisp and on
   top of that blurred rect, the text span must be positioned with a
   higher z-index. Only on tabs/views that actually draw connectors. */
.time-header .th-text {
  border-radius: 4px;
  padding: 0;
}
/* Per-time-header expand/collapse control (Sessions list only): a compact
   sibling of the time label that opens or closes just the sessions competing at
   that time. Smaller than the top bar's Expand/Collapse-all icon, and sits
   between the time text and the header's trailing rule. position/z-index lift it
   above the connector-overlay SVG (which paints over static content). */
.time-header .th-toggle {
  flex: 0 0 auto;
  align-self: center;
  display: inline-flex; align-items: center; justify-content: center;
  width: calc(18px * var(--fs)); height: calc(18px * var(--fs));
  /* Negative vertical margin keeps the header's height unchanged; the negative
     right margin pulls the time label in close to the chevron (the 6px header
     gap alone left it floating too far). */
  margin: calc(-4px * var(--fs)) -3px calc(-4px * var(--fs)) -2px;
  border-radius: 4px;
  color: var(--muted);
  font-size: calc(13px * var(--fs));
  position: relative; z-index: 1;
}
.time-header .th-toggle svg { width: 1em; height: 1em; }
.time-header .th-toggle:active { background: var(--accent-soft); }
@media (hover: hover) {
  .time-header .th-toggle:hover { color: var(--accent); }
}
/* A time-header with nothing expandable (only events/breaks at that time) still
   shows the chevron for alignment, but dimmed and inert. */
.time-header .th-toggle.disabled {
  opacity: .28;
  cursor: default;
  pointer-events: none;
}
body[data-active-tab="me"] .time-header .th-text,
body[data-active-view="session-detail"] .time-header .th-text,
#me-content .time-header .th-text {
  position: relative;
  z-index: 1;
}
/* Date headers sit directly above the first time-header of each day, so
   the time-header's blurred fade chip (which overscans upward) bleeds
   onto the date text and dims it. Lift the date header above the SVG
   overlay too — same treatment as the time-header chip — so its text
   stays crisp. Scoped to the same connector-drawing contexts. */
body[data-active-tab="me"] .date-header,
body[data-active-view="session-detail"] .date-header,
#me-content .date-header {
  position: relative;
  z-index: 1;
}

/* The list's own day row and time row stay in view: once the list has
   scrolled past one, it stays at the top, the time row under the day row,
   until the next one comes up and takes its place. So the day and time being
   looked at are always there, with no separate bar for them. (The time row
   keeps its expand control.)

   Where the two stick is set by updateStickyHeaders, as --stuck-date-top and
   --stuck-date-h (measured from inside the list's top padding, as sticky
   offsets are). It also marks the rows that are at the top (.stuck): those
   get the page's colour behind them (the ::before), so the list passes under
   them, while a row in its own place stays clear, as the connectors that pass
   behind it need. */
#content > .date-header, #me-content > .date-header, #search-results > .date-header,
#content > .time-header, #me-content > .time-header, #search-results > .time-header {
  position: sticky; z-index: 5;
}
#content > .date-header, #me-content > .date-header,
#search-results > .date-header { top: var(--stuck-date-top, -5px); }
#content > .time-header, #me-content > .time-header,
#search-results > .time-header { top: var(--stuck-date-h, 0px); }
#content > .date-header.stuck::before, #me-content > .date-header.stuck::before,
#search-results > .date-header.stuck::before,
#content > .time-header.stuck::before, #me-content > .time-header.stuck::before,
#search-results > .time-header.stuck::before {
  content: ""; position: absolute; z-index: -1;
  left: 0; right: 0;
  background: var(--stuck-bg, var(--bg));
  box-shadow: 0 0 0 100vmax var(--stuck-bg, var(--bg));
  clip-path: inset(0 -100vmax);
}
/* How far up the day row's colour reaches: to the list's top edge, or in
   Find (--stuck-cover, from updateStickyHeaders) only to the search box. */
#content > .date-header.stuck::before, #me-content > .date-header.stuck::before,
#search-results > .date-header.stuck::before {
  top: calc(-1 * var(--stuck-cover, 12px)); bottom: -2px;
}
#content > .time-header.stuck::before, #me-content > .time-header.stuck::before,
#search-results > .time-header.stuck::before {
  top: -2px; bottom: -3px;
}
/* Find's results are a list of their own inside the page, under the search
   box, which stays put; the rows stick under it. With no suggestions shown
   the first day row starts where it sticks, 4px under the box. */
.search-suggest:empty + #search-results > .date-header:first-child { margin-top: -6px; }
/* A list that opens with a day row has it start where it sticks, 3px under
   the list's top edge (the list's top padding is 8px), so the topmost rows do
   not move when scrolling starts. The connector overlays are put in as the
   list's first children, so the row may come right after one or two. */
#content > .date-header:first-child, #me-content > .date-header:first-child,
#content > svg + .date-header, #me-content > svg + .date-header {
  margin-top: -5px;
}
/* Sessions, Talks and Me: nothing sticks (the top bar says the day and time), and
   the list's leading day row, with the time row after it, is drawn above the
   list's start. --lead-pull is measured by updateStickyHeaders; the fallback
   is the two rows' height at the default type size. */
body[data-active-tab="sessions"][data-active-view="list"] #content > .date-header,
body[data-active-tab="talks"][data-active-view="list"] #content > .date-header,
body[data-active-tab="me"][data-active-view="schedule"] #content > .date-header,
#me-content > .date-header,
body[data-active-tab="sessions"][data-active-view="list"] #content > .time-header,
body[data-active-tab="talks"][data-active-view="list"] #content > .time-header,
body[data-active-tab="me"][data-active-view="schedule"] #content > .time-header,
#me-content > .time-header {
  position: relative; top: auto;
}
body[data-active-tab="sessions"][data-active-view="list"] #content > .date-header:first-child,
body[data-active-tab="talks"][data-active-view="list"] #content > .date-header:first-child,
body[data-active-tab="sessions"][data-active-view="list"] #content > svg + .date-header,
body[data-active-tab="talks"][data-active-view="list"] #content > svg + .date-header,
body[data-active-tab="me"][data-active-view="schedule"] #content > .date-header:first-child,
body[data-active-tab="me"][data-active-view="schedule"] #content > svg + .date-header,
#me-content > .date-header:first-child,
#me-content > svg + .date-header {
  margin-top: var(--lead-pull, calc(-32.4px * var(--fs) - 4px - var(--g-gap) * var(--sp)));
}
/* The Me schedule has no time rows between its bubbles: every bubble is the
   one gap from the next, and says its own time, hour and minutes only (the
   top bar says AM or PM), in one small type (--g-me-time).

   A session's time is in its handle (.sess-time, put there by makeBubble),
   over the arrow, the two together in the middle of the handle's height.
   Across, it is in the middle of the handle too: --g-me-pad from its right
   edge, and the handle reaches
   as far left as leaves the same on the time's other side. Every handle
   ends at one line, so every time does: the handle of a time as wide as
   "0:00" (--me-time-w4, measured by fitTextMetrics at every text size)
   starts where the bubbles of the other lists do, and a session with a
   wider time starts that much further left (--me-g, which makeBubble
   gives the bubble and fitTextMetrics keeps at the text size: the
   difference in whole pixels, so that the handle's edges stay sharp),
   its text staying where it was.

   A talk starts where its session's handle ends, and has its time in the
   room that leaves beside it (.th-beside), on the baseline of the talk's
   title (--th-pad), ending on the same line as the sessions' times.

   A time's row is still the list's own child, in its place before its
   bubble: the top bar reads the day and time from it, and the connectors
   put their blurred chip behind its text, where the spine passes. Beside a
   talk it is as tall as its line, and its bottom margin takes that height
   back, and the bubble's own top margin with it. The row of a time that
   starts with a session (.th-in) shows nothing.

   --me-x is what the handle is wider by here than in the other lists, and
   --me-d what more a talk moves over so that it starts at the handle's
   end. A session's text moves by both (they are used where those are
   sized), so that it still starts where its talks' text does. --me-bar is
   how wide a session's colour bar is drawn, which a browser makes a whole
   number of screen pixels (measured by fitTextMetrics). */
body[data-active-tab="me"][data-active-view="schedule"] #content,
#me-content {
  --me-x: max(0px, var(--me-time-w4, calc(1.9 * var(--g-me-time) * var(--fs))) + 2 * var(--g-me-pad)
                   - var(--g-well) * var(--sp));
  --me-d: max(0px, var(--me-bar, calc(var(--g-sess-bar) * var(--sp)))
                   + (var(--g-well) - var(--g-indent)) * var(--sp));
}
body[data-active-tab="me"][data-active-view="schedule"] #content > .time-header.th-beside,
#me-content > .time-header.th-beside {
  /* A talk's title has its capitals --g-pad-y under the bubble's top; the
     time's first line goes as far down as puts its baseline on the title's
     (--me-time-drop: the title's capital height less the time's own baseline
     in its line, both measured by fitTextMetrics). */
  --th-pad: calc(var(--g-pad-y) * var(--sp)
                 + var(--me-time-drop, calc((var(--g-title) * var(--cap) - var(--g-me-time) * (.075 + var(--base))) * var(--fs))));
  box-sizing: border-box;
  /* From the bubbles' left edge to where a session's time ends. */
  width: calc(var(--me-bar, calc(var(--g-sess-bar) * var(--sp))) + var(--g-well) * var(--sp)
              + var(--me-x) - var(--g-me-pad));
  height: calc(var(--th-pad) + 1.15em);
  padding-top: var(--th-pad);
  margin: calc(var(--g-gap) * var(--sp)) 0
          calc(-1 * (var(--th-pad) + 1.15em + var(--g-gap) * var(--sp)));
  font-size: calc(var(--g-me-time) * var(--fs));
  line-height: 1.15; white-space: nowrap;
  align-items: flex-start; justify-content: flex-end; gap: 0;
  pointer-events: none;
}
body[data-active-tab="me"][data-active-view="schedule"] #content > .time-header.th-beside .th-ap,
#me-content > .time-header.th-beside .th-ap {
  display: none;
}
/* A session's time, in its handle, over the arrow. The handle stacks the
   two and puts them in the middle of its height: the time's line is cut
   to its digits (--me-time-top is the room over them in the line and
   --me-time-bot the room under their baseline, both measured by
   fitTextMetrics), the arrow's box to the arrow, and the arrow starts
   --g-me-arrow under the digits. */
.sess-handle.has-time { flex-direction: column; }
.sess-handle .sess-time {
  position: relative; order: -1; flex: none; align-self: flex-end;
  margin: calc(-1 * var(--me-time-top, calc(var(--g-me-time) * (.075 + var(--base) - var(--cap)) * var(--fs)))) var(--g-me-pad)
          calc(var(--g-me-arrow) * var(--sp) - var(--me-time-bot, calc(var(--g-me-time) * (1.075 - var(--base)) * var(--fs)))) 0;
  font-size: calc(var(--g-me-time) * var(--fs)); font-weight: 600; line-height: 1.15;
  color: var(--muted); white-space: nowrap;
}
.sess-handle:not(.has-arrow) .sess-time {
  margin-bottom: calc(-1 * var(--me-time-bot, calc(var(--g-me-time) * (1.075 - var(--base)) * var(--fs))));
}
.sess-handle.has-time svg { flex: none; margin: calc(-.15 * var(--g-arrow) * var(--sp)) 0; }
#content > .bubble.timed, #me-content > .bubble.timed {
  margin-left: calc(-1 * var(--me-g, 0px));
}
body[data-active-tab="me"][data-active-view="schedule"] #content > .time-header.th-in,
#me-content > .time-header.th-in {
  /* Its margins are the bubbles' gap above and that gap taken back below,
     so that it sits at the top of its bubble and adds nothing between. */
  height: 0; margin: calc(var(--g-gap) * var(--sp)) 0 calc(-1 * var(--g-gap) * var(--sp));
  overflow: hidden; visibility: hidden;
}
/* While the connectors measure where a row belongs, it is put back there. */
/* Every day and time row scrolled past stays held at the top, under the
   ones after it. The browser draws each held row as a layer of its own, as
   wide as its cover, and far down a long list hundreds of them use up its
   drawing memory: it then stops drawing the page (a blank list, half a
   bottom bar). Only the last few can ever be seen, so the rest (.passed,
   set by updateStickyHeaders) are let go of: back in the flow far above
   the screen, and not drawn. */
#content > .date-header.passed, #me-content > .date-header.passed,
#search-results > .date-header.passed,
#content > .time-header.passed, #me-content > .time-header.passed,
#search-results > .time-header.passed {
  position: relative; top: auto; visibility: hidden;
}
.measuring-headers > .date-header, .measuring-headers > .time-header,
.measuring-headers > #search-results > .date-header,
.measuring-headers > #search-results > .time-header {
  position: relative !important; top: auto !important;
}
/* ── Bubble (the calendar entry) ───────────────────────────────────── */
.bubble {
  position: relative;
  background: var(--c-neutral-bg);
  --bar: 4px;
  border-left: calc(var(--bar) * var(--sp)) solid var(--c-neutral-fg);
  border-radius: var(--radius);
  /* All inner spacing and the inter-bubble gap scale with --sp (shrink with
     small text, capped at default for large text). The RIGHT inset reserves
     room for the +/− circle (which also shrink-scales). The LEFT inset and
     the colored border BOTH scale by --sp so they shrink together — and
     because session (6+12) and talk (3+15) left-edges each total 18px, they
     stay aligned at every scale. */
  margin: calc(var(--g-gap) * var(--sp)) 0;
  padding: calc(var(--g-pad-y) * var(--sp)) calc(var(--g-pad-r) * var(--sp)) calc(var(--g-pad-y) * var(--sp)) calc(var(--g-text) * var(--sp));
  min-height: calc(var(--g-min-h) * var(--sp));
  display: flex; flex-direction: column; justify-content: center;
  cursor: pointer;
  -webkit-user-select: none; user-select: none;
  transition: transform .08s ease, background .15s ease;
}
.bubble:active { transform: scale(.985); }
/* Not under a press that only puts a menu away (see the pointerdown
   handler after openItemMenuByKey): it acts on nothing, so nothing gives. */
body.no-press .bubble:active { transform: none; }
body.no-press .schedule-btn:active { transform: translateY(-50%); }
body.no-press .dh-add:active { transform: none; }

/* While the user is dragging the Me-pane resizer, the left content area and
   the Me pane both change width on every animation frame. Without help, every
   bubble in both panes re-measures on every frame — hundreds of bubbles, lots
   of work, frame drops. `content-visibility: auto` lets the browser skip
   layout and paint for bubbles that are scrolled off-screen, which is most of
   them in a long list. `contain-intrinsic-size` gives the skipped bubbles a
   placeholder height (estimated ~52px, close to typical) so the scrollbar
   doesn't jump as bubbles enter/leave the viewport. Restricted to the drag
   via `body.me-resizing` so normal interactions (where things like the
   connector SVG read offsetTop of every bubble) are unaffected. */
body.me-resizing .bubble {
  content-visibility: auto;
  contain-intrinsic-size: auto 52px;
}

.bubble.clr-blue    { background: var(--c-blue-bg);    border-left-color: var(--c-blue-fg); }
.bubble.clr-violet  { background: var(--c-violet-bg);  border-left-color: var(--c-violet-fg); }
.bubble.clr-emerald { background: var(--c-emerald-bg); border-left-color: var(--c-emerald-fg); }
.bubble.clr-amber   { background: var(--c-amber-bg);   border-left-color: var(--c-amber-fg); }
.bubble.clr-slate   { background: var(--c-slate-bg);   border-left-color: var(--c-slate-fg); }
.bubble.clr-rose    { background: var(--c-rose-bg);    border-left-color: var(--c-rose-fg); }
.bubble.clr-teal    { background: var(--c-teal-bg);    border-left-color: var(--c-teal-fg); }
.bubble.clr-indigo  { background: var(--c-indigo-bg);  border-left-color: var(--c-indigo-fg); }
.bubble.clr-pink    { background: var(--c-pink-bg);    border-left-color: var(--c-pink-fg); }
.bubble.clr-lime    { background: var(--c-lime-bg);    border-left-color: var(--c-lime-fg); }
.bubble.clr-gold    { background: var(--c-gold-bg);    border-left-color: var(--c-gold-fg); }
.bubble.clr-orange  { background: var(--c-orange-bg);  border-left-color: var(--c-orange-fg); }

.bubble-loc {
  /* The time/location prefix at the start of the subtitle line. Same font,
     size, and color as the author byline it precedes — no pill, no monospace.
     A plain " · " (identical to the separators WITHIN the byline) divides it
     from the author/presider that follows when both are present. */
  color: inherit;
}
/* The slight dim sits on the text content only, not the whole .bubble.
   Putting it on the bubble would make the bubble's background translucent
   too, so the connector spine running up behind a bubble would be faintly
   visible through it. Dimming just the title + subtitle keeps the look while
   the bubble's background stays fully opaque and cleanly hides the line. */
/* A bubble's padding above and below (--g-pad-y) is measured from the text,
   not from its line boxes: from the top of the first line's capitals, and
   from the last line's baseline. A line box has room above the capitals and
   below the baseline, and how much depends on the system's own font and on
   where the browser puts the baseline at that size; each line gives its
   share of that back with a negative margin. fitTextMetrics measures the
   room, in pixels, for a talk's title (--trim-t-top and -bot), a session's
   (--trim-s-...) and the second line (--trim-b-bot). Where it could not, a
   usual font's stands in: in a line box of line height L em the baseline is
   (L - 1) / 2 + base from the top, so there is (L - 1) / 2 + base - cap above
   the capitals and (L + 1) / 2 - base below the baseline. The title is the
   first line; the last is the second line, or the title where there is none
   (.lone). */
.bubble-title {
  font-size: calc(var(--g-title) * var(--fs)); line-height: var(--lh-title); font-weight: 600;
  margin-top: calc(-1 * var(--trim-t-top, calc(((var(--lh-title) - 1) / 2 + var(--base) - var(--cap)) * 1em)));
  overflow: hidden; text-overflow: ellipsis;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  opacity: .92;
}
.bubble-title.lone { margin-bottom: calc(-1 * var(--trim-t-bot, calc(((var(--lh-title) + 1) / 2 - var(--base)) * 1em))); }
.bubble-sub {
  font-size: calc(var(--g-sub) * var(--fs)); line-height: var(--lh-sub); color: var(--muted);
  margin-top: var(--g-sub-gap);
  margin-bottom: calc(-1 * var(--trim-b-bot, calc(((var(--lh-sub) + 1) / 2 - var(--base)) * 1em)));
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  opacity: .92;
}
/* The speaker is marked by an underline only — it inherits the gray byline
   color like every other author (no color override). */
.speaker {
  text-decoration: underline;
  text-decoration-thickness: 1.5px;
  text-underline-offset: 2px;
}
/* In affiliation / co-author search, the author(s) that caused this talk to
   be returned are brightened to the full text color (white in dark mode) so
   it's clear why the result matched. No bold — color carries it. */
.author-hit {
  color: var(--text);
}

/* ── Bubble kind styling — uniform across every view ──────────────────
   Talks and sessions look the SAME wherever they appear; the only
   view-specific treatment is the indentation/connectors on the Me schedule
   and session-detail (handled separately below). Everything else — bar
   thickness, text alignment, title size, the slight talk de-emphasis — is
   global so a talk bubble is a talk bubble and a session bubble is a session
   bubble, regardless of which list it's in.

   Sessions are the structurally bigger unit: a thicker accent bar and a
   slightly larger title. The padding above and below is the same for both. */
.bubble[data-kind="session"] {
  --bar: var(--g-sess-bar);
}
.bubble[data-kind="session"] .bubble-title {
  font-size: calc(var(--g-sess-title) * var(--fs));
  margin-top: calc(-1 * var(--trim-s-top, calc(((var(--lh-title) - 1) / 2 + var(--base) - var(--cap)) * 1em)));
}
.bubble[data-kind="session"] .bubble-title.lone {
  margin-bottom: calc(-1 * var(--trim-s-bot, calc(((var(--lh-title) + 1) / 2 - var(--base)) * 1em)));
}

/* Sessions-list disclosure chevron. Sits in the gap between the colored bar and
   the title; the gutter (anything left of the title) ALWAYS toggles the inline
   expand/collapse — see bubblePressAction for what the rest of
   the bubble does. Shown ONLY in the Sessions list, only for talk-bearing
   sessions (empty events get none). The session title is indented by --chev-gap,
   and the chevron auto-centers at gap/2 (changing the gap re-centers it) — it's a
   centred glyph, so the >/v stay put when it rotates 90deg on .expanded. The
   bar/text indent applies to every session in the list so their titles share one
   left edge. */
body[data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"] {
  --chev-gap: 25px;
  --chev-size: 16px;
  padding-left: calc(var(--chev-gap) * var(--sp));
}
body[data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"]::before {
  content: ""; position: absolute; top: 50%;
  left: calc(var(--chev-gap) * var(--sp) / 2);
  width: var(--chev-size); height: var(--chev-size);
  transform: translate(-50%, -50%);
  background-color: var(--muted);
  -webkit-mask: center / var(--chev-size) var(--chev-size) no-repeat url("data:image/svg+xml,%3Csvg%20xmlns%3D%27http%3A//www.w3.org/2000/svg%27%20viewBox%3D%270%200%2024%2024%27%20fill%3D%27none%27%20stroke%3D%27black%27%20stroke-width%3D%272.4%27%20stroke-linecap%3D%27round%27%20stroke-linejoin%3D%27round%27%3E%3Cpath%20d%3D%27M9%206l6%206-6%206%27/%3E%3C/svg%3E");
          mask: center / var(--chev-size) var(--chev-size) no-repeat url("data:image/svg+xml,%3Csvg%20xmlns%3D%27http%3A//www.w3.org/2000/svg%27%20viewBox%3D%270%200%2024%2024%27%20fill%3D%27none%27%20stroke%3D%27black%27%20stroke-width%3D%272.4%27%20stroke-linecap%3D%27round%27%20stroke-linejoin%3D%27round%27%3E%3Cpath%20d%3D%27M9%206l6%206-6%206%27/%3E%3C/svg%3E");
  opacity: .8; pointer-events: none;
  transition: transform .18s ease;
}
/* Unexpandable (talk-less) sessions show a small leaf-dot in place of the
   disclosure chevron — a positive "this is a leaf, nothing to open here" marker
   rather than a dimmed, still-chevron-shaped control that invites a tap and then
   disappoints. It reuses the chevron's centered gutter slot, so every title in
   the list keeps the same left edge. (A press goes to the session's detail —
   see bubblePressAction.) */
body[data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"].empty-session::before {
  width: calc(5px * var(--sp)); height: calc(5px * var(--sp));
  border-radius: 50%;
  -webkit-mask: none; mask: none;
  background-color: var(--muted);
  opacity: .55;
}
body[data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"].expanded::before {
  transform: translate(-50%, -50%) rotate(90deg);
}
/* Where a session's talks can be opened under it (the Sessions list, and a
   scheduled session on the Me schedule), the session has a handle
   (.has-handle and its .sess-handle child, both set by makeBubble): a strip
   after the colour bar, tinted with the bar's colour, holding an arrow that
   turns down while the talks are open. A press on it (or anywhere left of the
   title) opens and closes the talks; the rest of the row goes to the
   session's detail, as a talk's row does (see bubblePressAction).

   A session without talks, in those same two places, has the strip too, so
   that the sessions look alike, but no arrow: there is nothing to open, and
   a press anywhere on it goes to its detail.

   The strip is 20px wide, after the session's own 5px bar. The session's
   text starts 35px from its left edge, which is where the text of a talk
   opened under it starts (a talk is indented 23px, its bar is 3px and its
   text 8px after that), so the two share one left edge. Nothing about the
   talks changes, and the connector still drops from the session's bar. */
.bubble[data-kind="session"].has-handle,
body[data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"] {
  padding-left: calc(var(--g-sess-text) * var(--sp) + var(--me-x, 0px) + var(--me-d, 0px) + var(--me-g, 0px));
}
.sess-handle {
  position: absolute; left: 0; top: 0; bottom: 0;
  width: calc(var(--g-well) * var(--sp) + var(--me-x, 0px) + var(--me-g, 0px));
  display: flex; align-items: center; justify-content: center;
  /* The tint is the bubble's own bar colour, which only its border carries:
     inherit it down to the layer that paints it. */
  border: 0 solid; border-left-color: inherit;
  color: var(--text);
  pointer-events: none;
}
.sess-handle::before {
  content: ""; position: absolute; inset: 0;
  border-left: calc(var(--g-well) * var(--sp) + var(--me-x, 0px) + var(--me-g, 0px)) solid; border-left-color: inherit;
  opacity: var(--g-well-op);
}
.sess-handle svg {
  position: relative;
  width: calc(var(--g-arrow) * var(--sp)); height: calc(var(--g-arrow) * var(--sp));
  opacity: var(--g-arrow-op);
  transition: transform .18s ease;
}
.bubble.expanded > .sess-handle svg { transform: rotate(90deg); }
/* The tuning panel, when the browser would not open it as a window of its
   own (see openTuner): docked in a corner of the page. */
#tuner-frame {
  position: fixed; right: 8px; bottom: 8px; z-index: 9999;
  width: min(350px, calc(100vw - 16px)); height: 58vh;
  border: 1px solid var(--line); border-radius: var(--radius-base);
  background: #16161a; box-shadow: 0 6px 24px rgba(0,0,0,.45);
}
/* On a phone it is the top of the screen (--tuner-h of its height), and the
   whole app (the pinned shell, see body) is the rest below it, so that none
   of the app is under it. */
:root { --tuner-h: 40%; }
#tuner-frame.top {
  top: 0; left: 0; right: auto; bottom: auto;
  width: 100%; height: var(--tuner-h);
  border-width: 0 0 1px; border-radius: 0;
}
body.tuning { top: var(--tuner-h); }
body.tuning #topbar { height: calc(var(--top-h) - var(--tuck)); padding-top: 0; }
/* A long list draws only the rows near the screen (see winBuild). A .win-gap
   stands where a run of undrawn rows would be: as tall as they are, with a
   row's own margins, so the rows and the day and time rows around it sit
   where they would in the full list. The list keeps its own place while rows
   come and go (winShow), so the browser's scroll anchoring is off there. */
.win-gap {
  margin: calc(var(--g-gap) * var(--sp)) 0;
  pointer-events: none;
}
#content.win-list, #me-content.win-list { overflow-anchor: none; }
/* Static hint at the bottom of the Sessions and Talks lists (see
   appendListHint). */
.sess-list-hint {
  text-align: center; margin: 22px auto 16px; padding: 0 16px;
  font-size: calc(12px * var(--fs)); line-height: 1.5; color: var(--muted);
}

/* Talks are lighter: a thinner accent bar. A talk's text starts the same
   distance from that bar wherever the talk is listed: alone in the Talks
   list, or moved right under its session (see --g-indent below), where that
   distance puts it under the session's text. (The slight opacity dim is on
   the base .bubble, shared by both.) */
.bubble[data-kind="talk"] {
  --bar: var(--g-talk-bar);
  padding-left: calc(var(--g-talk-text) * var(--sp));
}

/* The ONE genuinely view-specific difference: indent talks so they nest
   visually under their parent session. This is a CONTAINMENT cue, so it
   applies where a parent session sits directly above its child talks — the
   Me schedule and session-detail. The Talks list holds talks only and has
   no indent.

   Find's results mix the two kinds, so there a talk is indented too and a
   session has its handle and opens in place (see findBubbleOpts): each looks
   as it does on the Sessions list, and the two can be told apart at a glance. */
body[data-active-view="schedule"]       .bubble[data-kind="talk"],
body[data-active-view="session-detail"] .bubble[data-kind="talk"],
#me-content                              .bubble[data-kind="talk"],
#search-results > .bubble[data-kind="talk"] {
  /* Nesting indent is whitespace, so it shrinks with small text (via --sp)
     but never grows past its default — matching the vertical-margin rule.
     The same indent as .session-expansion. A nested talk sits further right
     than its session's bar and handle begin, by as much as puts its text
     under the session's text. */
  margin-left: calc(var(--g-indent) * var(--sp) + var(--me-x, 0px) + var(--me-d, 0px));
}
/* In a session detail, the "Details" heading and body keep the indent they
   have in a talk's detail (under the head card's left edge), not the indent
   of the talk bubbles listed above them. The z-index lift is
   essential: the session-detail connector SVG overlay (position:absolute,
   z-index:0) paints a blurred page-colored layer OVER static content, dimming
   anything beneath it — so without this the Details heading/body looked muted
   next to the talk bubbles (which are themselves lifted). Same fix as
   .date-header / .section-title--bright. */
body[data-active-view="session-detail"] .section-title,
body[data-active-view="session-detail"] .abstract-body {
  position: relative;
  z-index: 1;
}
/* What the schedule has to say about an item is said on its circle: filled
   when it is on, a thin ring when it is partly on or on through its session,
   a red ring when adding it would collide (see .schedule-btn below). The one
   ring that goes around a bubble is that of a conflict on the Me schedule,
   where a red connector runs into it. It goes around the whole bubble, its
   colour bar included. An inset shadow on the bubble
   itself stops at the bar (the bar is its border), so the ring is drawn by a
   layer that covers the bar as well; being a layer on top, it also stays
   clear of a session's handle. The classes below only pick the ring
   (--ring); the bubble keeps its size. */
.bubble::after {
  content: ""; position: absolute;
  top: 0; right: 0; bottom: 0; left: calc(-1 * var(--bar) * var(--sp));
  border-radius: inherit;
  box-shadow: var(--ring, none);
  pointer-events: none;
}

/* "Partial" — session is not in schedule, but at least one of its talks is.
   A thin, lower-opacity outline around its +, so it sits between unscheduled
   and fully added. */
.bubble.partial .schedule-btn {
  box-shadow: inset 0 0 0 var(--g-ring-thin) var(--accent-faint);
}

/* Keyboard-navigation cursor (two-pane / wide layouts only): a cool-blue ring
   just outside the bubble, plus a faint blue lift. Deliberately blue (not the
   warm --accent) so it never reads as the orange "partial" schedule
   ring. Uses `outline` (not box-shadow) so it composes with those inset rings
   when a bubble is both selected and scheduled. */
.bubble.selected {
  outline: 1.5px solid var(--sel-ring);
  outline-offset: 1px;
  background-image: linear-gradient(var(--sel-soft), var(--sel-soft));
}
/* A Talk/Session detail's own header card is the "main bubble" of that view, so
   it carries the same blue keyboard-selection ring as a list bubble. */
.detail-head.selected {
  outline: 1.5px solid var(--sel-ring);
  outline-offset: 2px;
}
/* Keyboard selection of an author name / affiliation inside a Talk detail
   (the ↓ from the header walks authors → affiliations → session). Same blue
   ring. */
.author-line .author-name.selected,
.inst-list .inst-long.selected {
  outline: 1.5px solid var(--sel-ring);
  outline-offset: 2px;
  border-radius: 4px;
}

.schedule-btn {
  /* Shrinks with small text (via --sp), capped at default for large text —
     matching the bubble margins. The glyph is drawn as two bars (::before
     horizontal, ::after vertical) that are absolutely centered, so the +/-
     is always dead-center regardless of font metrics. --sb-d is the circle
     diameter; bars are sized from it. */
  --sb-d: calc(var(--g-plus) * var(--sp));
  position: absolute; top: 50%; right: calc(var(--g-plus-r) * var(--sp));
  transform: translateY(-50%);
  width: var(--sb-d); height: var(--sb-d);
  border-radius: 50%;
  background: rgba(255,255,255,.55);
  color: var(--text);
  display: block;          /* bars are positioned against this box */
}
/* Horizontal bar — present in BOTH states (it's the "−", and the crossbar of
   the "+"). Vertical bar (::after) is added only when NOT scheduled, turning
   the minus into a plus. Both centered via the 50%/50% + translate trick. */
.schedule-btn::before,
.schedule-btn::after {
  content: "";
  position: absolute; top: 50%; left: 50%;
  background: currentColor;
  border-radius: 1px;
}
.schedule-btn::before {              /* horizontal bar */
  width: calc(var(--sb-d) * 0.42); height: calc(var(--sb-d) * 0.066);
  transform: translate(-50%, -50%);
}
.schedule-btn::after {               /* vertical bar (plus only) */
  width: calc(var(--sb-d) * 0.066); height: calc(var(--sb-d) * 0.42);
  transform: translate(-50%, -50%);
}
/* Scheduled => minus: hide the vertical bar. */
.bubble.added .schedule-btn::after { display: none; }
@media (prefers-color-scheme: dark) {
  .schedule-btn { background: rgba(255,255,255,.12); }
}
.bubble.added .schedule-btn {
  background: var(--accent); color: white;
}
/* "Implicit" — a talk that is on the schedule only through its scheduled
   session (see isOnSchedule). It keeps the − (it can be taken off), but is
   not shown as added in its own right: the plain, unfilled circle, with the
   thin outline a .partial session's + has (below). */
/* A scheduled item that overlaps another one (meConflictGroups sets the class)
   gets a red ring, listed-through-a-session or not. */
.bubble.added.conflict,
.bubble.added.implicit.conflict { --ring: inset 0 0 0 var(--g-ring) var(--conflict-line); }
/* On the Me schedule (the Me tab's list, and the wide layout's Me pane)
   everything listed is on the schedule, so a ring on a circle saying how
   adds nothing: only the conflict ring is drawn there. */
#me-content .bubble .schedule-btn,
body[data-active-view="schedule"] #content .bubble .schedule-btn {
  box-shadow: none;
}
.bubble.added.implicit .schedule-btn {
  background: rgba(255,255,255,.55); color: var(--text);
  box-shadow: inset 0 0 0 var(--g-ring-thin) var(--accent-faint);
}
@media (prefers-color-scheme: dark) {
  .bubble.added.implicit .schedule-btn { background: rgba(255,255,255,.12); }
}
.schedule-btn:active { transform: translateY(-50%) scale(.92); }
/* A + whose item would collide with something on the schedule (see
   wouldConflict): a ring in the red of the Me schedule's conflict marks. */
.bubble.clash:not(.added) .schedule-btn,
.dh-add.clash:not(.added) {
  box-shadow: inset 0 0 0 var(--g-ring) var(--conflict-line);
}

/* ── Map view ──────────────────────────────────────────────────────────
   A room on a session/talk detail is a link (.loc-link) when the venue map
   has it, and the menu a hold on a + opens has a "Locate" line for it; both
   open the Map view: a floor picker, the map itself (pan,
   pinch, wheel, +/− buttons), then a detail head naming the room. Colours:
   the rooms the conference uses, the hallways, the restrooms and the ways up
   and down each get one, and the selected room gets its own. A room the
   conference does not use is plain: lighter than the ground, with a grey
   edge. */
:root {
  --map-ground:       #edebe5;
  --map-hall:         #d3d0c7;
  --map-room:         #c6d6f7;
  --map-room-line:    #6c8fdc;
  --map-unused:       #f8f7f3;
  --map-unused-line:  #aeaba2;
  --map-hot:          #d6541c;
  --map-hot-line:     #9c3a10;
  --map-hot-text:     #ffffff;
  --map-restroom:     #e0d1f3;
  --map-restroom-ink: #6d3fb8;
  --map-way:          #c5e7e0;
  --map-way-ink:      #0b7a70;
  --map-entrance:     #059669;
}
@media (prefers-color-scheme: dark) {
  :root {
    --map-ground:       #18181a;
    --map-hall:         #3b3b41;
    --map-room:         #24345c;
    --map-room-line:    #5f84d8;
    --map-unused:       #26262a;
    --map-unused-line:  #5d5d66;
    --map-hot:          #ff8c5c;
    --map-hot-line:     #ffc3a8;
    --map-hot-text:     #1d0e06;
    --map-restroom:     #3a2a55;
    --map-restroom-ink: #c9aef2;
    --map-way:          #173f3a;
    --map-way-ink:      #7ad8cc;
    --map-entrance:     #34d399;
  }
}
.loc-link.clickable {
  cursor: pointer;
  text-decoration: underline solid var(--link-line);
  text-decoration-thickness: 1px;
  text-underline-offset: 3px;
  -webkit-tap-highlight-color: var(--accent-soft);
}
.loc-link.clickable:hover,
.loc-link.clickable:active {
  color: var(--accent);
  text-decoration-color: var(--accent);
}
/* The view is exactly as tall as the pane it is in, and the map takes whatever
   the picker leaves over. Nothing is left to scroll, so the wheel is free to
   mean "zoom" and nothing else. Only a pane too short to give the map its
   minimum height scrolls. */
.map-view {
  display: flex; flex-direction: column;
  /* Down into the pane's bottom padding, to leave under the map what the
     pane leaves over the picker. */
  height: calc(100% + 16px); margin-bottom: -16px;
}
.map-view > * { flex: 0 0 auto; }
.map-bar { margin: 0 0 10px; display: flex; gap: 6px; }
/* The picker: the name of the floor on screen, with the list of floors laid
   over it unseen, so that a press anywhere on it opens the list. The name is
   the longest form of it that fits (fitName in renderMapView); the list
   always gives every floor's name in full. */
.map-floor {
  position: relative;
  display: flex; align-items: center; gap: 8px;
  flex: 1 1 0; min-width: 0;
  height: 40px; padding: 0 12px;
  border-radius: var(--radius-base);
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--text);
  font: inherit; font-size: calc(15px * var(--fs)); font-weight: 600;
}
.map-floor-name {
  flex: 1 1 0; min-width: 0;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.map-floor-open {
  flex: 0 0 auto; width: 12px; height: 12px;
  fill: none; stroke: currentColor; stroke-width: 2.2;
  stroke-linecap: round; stroke-linejoin: round;
}
.map-pick {
  position: absolute; inset: 0;
  width: 100%; height: 100%; margin: 0; padding: 0; border: 0;
  opacity: 0; cursor: pointer;
  /* 16px: a smaller control makes a phone zoom the page when it opens. */
  font: inherit; font-size: 16px;
  -webkit-appearance: none; appearance: none;
}
.map-floor:has(.map-pick:focus-visible) { outline: 2px solid var(--accent); outline-offset: 1px; }
/* Beside the picker, where there is a mouse: up a floor over down a floor.
   Touch screens page by swiping the map and do not show them. */
.map-pager {
  display: none;
  flex: 0 0 30px; flex-direction: column; gap: 2px;
}
.map-pager-btn {
  flex: 1 1 0; min-height: 0; padding: 0;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--text);
  display: flex; align-items: center; justify-content: center;
  cursor: pointer;
}
.map-pager-btn:hover { background: var(--accent-soft); color: var(--accent); }
.map-pager-btn:disabled { opacity: .4; cursor: default; background: var(--surface); color: var(--text); }
.map-pager-btn svg {
  width: 14px; height: 14px;
  fill: none; stroke: currentColor; stroke-width: 2;
  stroke-linecap: round; stroke-linejoin: round;
}
@media (hover: hover) and (pointer: fine) {
  .map-pager { display: flex; }
}
.map-stage {
  position: relative;
  width: 100%;
  flex: 1 1 0; min-height: min(180px, 60vw);
  border-radius: var(--radius-base);
  border: 1px solid var(--line);
  background: var(--map-ground);
  overflow: hidden;
  /* The map owns every gesture that starts on it: a drag pans it and a pinch
     zooms it, rather than scrolling or zooming the page. */
  touch-action: none;
  -webkit-user-select: none; user-select: none;
  -webkit-touch-callout: none;
  cursor: grab;
}
.map-stage.dragging { cursor: grabbing; }
/* A swipe up or down on the whole floor pages to the next or previous one,
   which arrives from the side it was pulled from. */
/* A talk's detail arriving by a swipe from its neighbour in the session
   (see talkStep): the next talk comes up from below, the previous one down
   from above. */
@keyframes talk-in-from-above { from { transform: translateY(-28px); opacity: 0; } }
@keyframes talk-in-from-below { from { transform: translateY(28px);  opacity: 0; } }
#content.talk-in-from-above > * { animation: talk-in-from-above .18s ease-out; }
#content.talk-in-from-below > * { animation: talk-in-from-below .18s ease-out; }
@media (prefers-reduced-motion: reduce) {
  #content.talk-in-from-above > *, #content.talk-in-from-below > * { animation: none; }
}
@keyframes map-in-up   { from { transform: translateY(30%);  opacity: 0; } }
@keyframes map-in-down { from { transform: translateY(-30%); opacity: 0; } }
.map-svg.map-in-up   { animation: map-in-up .22s ease-out; }
.map-svg.map-in-down { animation: map-in-down .22s ease-out; }
@media (prefers-reduced-motion: reduce) {
  .map-svg.map-in-up, .map-svg.map-in-down { animation: none; }
}
.map-svg { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
.map-area {
  stroke: var(--map-ground); stroke-width: 1;
  stroke-linejoin: round;
  vector-effect: non-scaling-stroke;
}
.map-hall { fill: var(--map-hall); stroke: none; }
.map-room {
  fill: var(--map-room);
  stroke: var(--map-room-line); stroke-width: 1.25;
  cursor: pointer;
}
.map-room.unused {
  fill: var(--map-unused);
  stroke: var(--map-unused-line); stroke-width: 1;
}
.map-room.hot {
  fill: var(--map-hot);
  stroke: var(--map-hot-line); stroke-width: 2;
}
.map-restroom {
  fill: var(--map-restroom);
  stroke: var(--map-restroom-ink); stroke-width: .75;
}
.map-entrance { fill: var(--map-entrance); }
.map-stairs, .map-elevator, .map-escalator {
  fill: var(--map-way);
  stroke: var(--map-way-ink); stroke-width: .75;
}
/* A label may run past its room, over the ground and whatever is next to
   it. So each is edged in the colour of what it names: the edge does not show
   inside the room, and keeps the name legible outside it. */
.map-label {
  fill: var(--text);
  font-weight: 600;
  text-anchor: middle;
  pointer-events: none;
  paint-order: stroke;
  stroke: var(--map-room); stroke-linejoin: round;
}
.map-label.hall { stroke: var(--map-hall); }
.map-label.unused { fill: var(--muted); font-weight: 500; stroke: var(--map-unused); }
.map-label.hot { fill: var(--map-hot-text); font-weight: 700; stroke: var(--map-hot); }
.map-note {
  fill: var(--text);
  font-weight: 600;
  text-anchor: middle;
  paint-order: stroke;
  stroke: var(--map-ground); stroke-linejoin: round;
  pointer-events: none;
}
.map-icon { pointer-events: none; fill: var(--map-way-ink); }
.map-icon .ln {
  fill: none;
  stroke: var(--map-way-ink); stroke-width: 1.8;
  stroke-linecap: round; stroke-linejoin: round;
}
.map-icon-restroom { fill: var(--map-restroom-ink); }
/* Stairs and escalators are drawn as steps: evenly spaced lines across the
   run, the same distance apart on every staircase (MAP_STEP_PX). */
.map-steps {
  fill: none;
  stroke: var(--map-way-ink); stroke-width: 1;
  vector-effect: non-scaling-stroke;
  pointer-events: none;
}
/* An arrow along a staircase or an escalator, pointing the way to the floor
   named at its tip. It is part of the map, and grows and shrinks with it; the
   name is a label, the size of the others. Both take a tap, as does the run
   under the arrow (.hit): it goes to that floor. */
.map-arrow, .map-way-name { cursor: pointer; }
.map-arrow .ln { fill: none; stroke: var(--text); stroke-linecap: round; }
.map-arrow .hd { fill: var(--text); }
.map-arrow .hit { fill: none; stroke: transparent; pointer-events: stroke; }
.map-way-name {
  fill: var(--text);
  font-weight: 600;
  text-anchor: middle;
  paint-order: stroke;
  stroke: var(--map-ground); stroke-linejoin: round;
}
.map-icon-entrance .dot {
  fill: var(--map-entrance);
  stroke: var(--map-ground); stroke-width: 1.5;
}
.map-icon-entrance .arrow {
  fill: none;
  stroke: #fff; stroke-width: 1.8;
  stroke-linecap: round; stroke-linejoin: round;
}
/* One short mark per floor down the right edge of the map, the floor on
   screen darker. They follow the picker's order, which is also the order a
   swipe pages in. Like a scroll bar they show only when a floor arrives and
   while the map is pulled towards another, then fade: they take no room from
   the map, and are not a control (the picker is). */
.map-rail {
  position: absolute; right: 5px; top: 50%;
  transform: translateY(-50%);
  display: flex; flex-direction: column; gap: 3px;
  max-height: 70%;
  pointer-events: none;
  opacity: 0; transition: opacity .4s ease-out;
}
.map-rail.on { opacity: 1; transition: none; }
.map-rail i {
  flex: 0 1 18px; min-height: 3px;
  width: 3px; border-radius: 2px;
  background: var(--text); opacity: .2;
}
.map-rail i.on { opacity: .85; }
/* The floors an elevator stops at, listed beside it when it is tapped: the
   highest first, the floor on screen among them but not a choice. */
.map-lift-hit { fill: none; pointer-events: all; }
[data-lift] { cursor: pointer; }
.map-menu {
  position: absolute; left: 0; top: 0;
  display: flex; flex-direction: column;
  max-width: calc(100% - 12px); max-height: calc(100% - 12px);
  overflow-y: auto; touch-action: pan-y;
  padding: 4px;
  border-radius: var(--radius-base);
  border: 1px solid var(--line);
  background: var(--surface);
  box-shadow: 0 2px 10px rgba(0,0,0,.22);
}
.map-menu-item {
  flex: 0 0 auto;
  padding: 8px 12px;
  border: 0; border-radius: 6px;
  background: none; color: var(--text);
  font: inherit; font-size: calc(14px * var(--fs)); font-weight: 600;
  text-align: left; white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.map-menu-item:hover, .map-menu-item:active { background: var(--accent-soft); color: var(--accent); }
.map-menu-item:disabled { background: none; color: var(--muted); cursor: default; }
.map-zoom {
  position: absolute; right: 10px; bottom: 10px;
  display: flex; flex-direction: column; gap: 6px;
}
.map-zoom-btn {
  width: 40px; height: 40px; padding: 0;
  border-radius: var(--radius-base);
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--text);
  display: flex; align-items: center; justify-content: center;
  box-shadow: 0 1px 4px rgba(0,0,0,.18);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.map-zoom-btn:active { background: var(--accent-soft); color: var(--accent); }
/* On a phone the map is short and wide, and a column of buttons would cover a
   good part of it: lay them along the bottom edge instead. */
@media (max-width: 640px) {
  .map-zoom { flex-direction: row; }
  .map-zoom-btn { width: 38px; height: 38px; }
}
.map-zoom-btn:disabled { opacity: .4; cursor: default; }
.map-zoom-btn svg {
  width: 18px; height: 18px;
  fill: none; stroke: currentColor; stroke-width: 2;
  stroke-linecap: round; stroke-linejoin: round;
}

/* ── Empty state ───────────────────────────────────────────────────── */
.empty {
  padding: 60px 24px;
  text-align: center;
  color: var(--muted);
  font-size: calc(14px * var(--fs));
}

/* Sync-status line at the top of the Me tab. Subtle — informational,
   not a CTA. */
.sync-banner {
  margin: 0 0 12px;
  padding: 8px 12px;
  background: var(--surface-2);
  border-radius: var(--radius);
  color: var(--muted);
  font-size: calc(12px * var(--fs));
  text-align: center;
}

/* Settings section below Notes on the Me page. */
.me-settings {
  margin: 24px 0 24px;
}
/* About is the last block on the page — a little extra room beneath it. */
.me-about { margin-bottom: 32px; }
/* The "Conference Settings" heading stands a little further off the row of
   buttons under it than a heading does from text. */
.me-settings:not(.me-about) > .section-title { margin-bottom: 12px; }
/* Text-size control row: magnifying-glass zoom-out / "130%" / zoom-in. The step buttons mirror
   the pill styling of .copy-notes-btn; a button dims when its rail is
   reached (disabled). The cluster is centered. */
.fs-control {
  display: flex; align-items: center; justify-content: center;
  gap: 10px;
}
.fs-control .fs-btn {
  flex: 0 0 auto;
  display: inline-flex; align-items: center; justify-content: center;
  /* Height matches the .copy-notes-btn at default zoom (its 8px padding +
     1px borders + ~17px text line ≈ 36px) so the two buttons read as the
     same control family. Fixed (doesn't track --fs) — the zoom control
     shouldn't resize itself as you zoom. */
  height: 36px;
  padding: 0 18px;
  border-radius: var(--radius-base);
  background: var(--surface-2);
  color: var(--text);
  border: 1px solid var(--line);
  -webkit-tap-highlight-color: var(--accent-soft);
}
.fs-control .fs-btn svg { display: block; width: 20px; height: 20px; }
.fs-control .fs-btn:active:not(:disabled) {
  background: var(--accent-soft); border-color: var(--accent); color: var(--accent);
}
.fs-control .fs-btn:disabled { opacity: .4; cursor: default; }
.fs-control .fs-pct {
  flex: 0 0 auto;
  /* As wide as a button (36px of padding, a 20px symbol, 2px of border), so
     the two step buttons stand directly over the first and last of the
     three buttons in the row below. */
  width: 58px; text-align: center;
  /* Fixed at the base size (no var(--fs)) so the readout itself doesn't
     resize as you step — it stays a stable reference while everything
     around it scales. */
  font-size: 15px; font-variant-numeric: tabular-nums;
  color: var(--muted);
}

/* Notes section header laid out as a row: the "NOTES" label on the left, a
   compact copy-everything control pinned right. The .section-title margins
   are preserved (the row IS the title element), so the box still sits the
   same distance below. */
.notes-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
/* The label inside the row must not inherit the row's flex stretching; it
   keeps the title's letter-spacing/size from .section-title. */
.notes-head > span:first-child { flex: 0 1 auto; }
.notes-copy-all {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: 0 0 auto;
  padding: 4px 9px;
  /* The corners of the Notes box it sits above. */
  border-radius: var(--radius);
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--muted);
  cursor: pointer;
  /* Its own size and weight, not the ones of the .section-title it sits in. */
  font-size: calc(11px * var(--fs));
  font-weight: 600;
  letter-spacing: normal;
  text-transform: none;
  -webkit-tap-highlight-color: var(--accent-soft);
  transition: color .12s, border-color .12s, background .12s;
}
.notes-copy-all:hover { color: var(--text); }
.notes-copy-all:active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}
.notes-copy-ico {
  display: inline-flex;
  font-size: calc(13px * var(--fs));   /* sizes the 1em SVG */
  line-height: 0;
}
.notes-copy-label { white-space: nowrap; }

/* Attribution block, inside the About section on the Me page. Center-aligned
   content (the section label above stays left). */
.me-attribution {
  text-align: center;
  color: var(--muted);
  font-size: calc(14px * var(--fs));
  margin: 0;
}
/* The conference and its curator credit, first under "About". Matches the
   muted, centered attribution styling below it, and is set as far from it as
   the rights note is. */
.me-curator {
  text-align: center;
  color: var(--muted);
  font-size: calc(14px * var(--fs));
  margin: 0 0 10px;
}
/* Split-rights notice, set slightly apart from the name above it. */
.me-rights {
  margin-top: 10px;
}
/* Subtle link — inherits the muted attribution color rather than the loud
   accent, with just a faint underline to signal it's tappable. */
.me-attribution-link {
  color: inherit;
  text-decoration: underline;
  text-decoration-color: var(--line);
  text-underline-offset: 2px;
}
.me-attribution-link:active { color: var(--accent); }
/* The conference's buttons, in a row under the text-size control, each a
   symbol: the venue map (when the conference has
   one), what is hidden, and reset.
   Quiet pills in the muted gray of the text around them, like the text-size
   buttons above. Reset clears everything this device has saved for the
   conference (see resetConference) — after a confirmation sheet, which is
   where the red is. */
.me-actions {
  display: flex; justify-content: center; flex-wrap: wrap; gap: 10px;
  margin: 10px 0 0;
}
.me-action-btn {
  display: inline-flex; align-items: center; justify-content: center;
  height: 36px; padding: 0 18px;
  border-radius: var(--radius-base);
  background: var(--surface-2);
  color: var(--muted);
  border: 1px solid var(--line);
  font-size: 14px; font-weight: 600;
  -webkit-tap-highlight-color: var(--accent-soft);
}
.me-action-btn svg { display: block; width: 20px; height: 20px; }
.me-action-btn:active { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }

/* ── Search bar ────────────────────────────────────────────────────── */
.search-controls {
  /* Stays at the very top of the list while it scrolls: it reaches up through
     the list's 8px top padding (which a sticky box otherwise stops under,
     leaving a strip above it where the list showed), and its colour runs out
     to both sides, so nothing passes above or beside the box. */
  position: sticky; top: -8px;
  margin-top: -8px;
  background: var(--bg);
  box-shadow: 0 0 0 100vmax var(--bg);
  clip-path: inset(0 -100vmax);
  padding: 12px 0 10px;
  z-index: 5;
  display: flex; align-items: center; gap: 8px;
}
.search-controls input[type=search] {
  flex: 1 1 auto; min-width: 0;
  width: 100%;
  height: 40px;
  padding: 0 12px;
  font-size: calc(15px * var(--fs));
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  color: var(--text);
  outline: none;
}
.search-controls input[type=search]:focus {
  border-color: var(--accent);
}
/* One-tap suggestion bubbles under the search box — exact affiliation /
   co-author jumps that mirror the tappable names and affiliations in the
   detail views. Sits between the (sticky) input and the results list. */
.search-suggest {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 2px 4px;
}
.search-suggest:empty { display: none; }
.search-suggest .suggest-bubble {
  font: inherit;
  font-size: calc(12px * var(--fs));
  font-weight: 600;
  color: var(--accent);
  background: var(--accent-soft);
  border: 1px solid transparent;
  padding: 4px 11px;
  border-radius: calc(var(--g-pill-r) * var(--fs));
  cursor: pointer;
  -webkit-tap-highlight-color: var(--accent-soft);
  white-space: nowrap;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.search-suggest .suggest-bubble:hover,
.search-suggest .suggest-bubble:active {
  border-color: var(--accent);
}
/* Keyboard-selected suggestion pill — same blue ring as a selected bubble. */
.search-suggest .suggest-bubble.selected {
  outline: 1.5px solid var(--sel-ring);
  outline-offset: 1px;
  border-color: var(--sel-ring);
}

/* ── Session / Talk detail views ───────────────────────────────────── */
.detail-head {
  position: relative;
  padding: 14px calc(56px * var(--sp)) 16px 16px;   /* title at its original indent */
  border-radius: var(--radius);
  background: var(--c-neutral-bg);
  border-left: 4px solid var(--c-neutral-fg);
  margin-bottom: 16px;
  /* A tap on the card itself does nothing: only the names and the place
     in it, and its circle, act. A hold or a right-click on it opens the
     circle's menu (see addTargetAt), so its text is not for selecting — no
     mobile text-selection popup ("search web…") or long-press callout on
     the title. */
  -webkit-user-select: none; user-select: none;
  -webkit-touch-callout: none;
}
.detail-head.clr-blue    { background: var(--c-blue-bg);    border-left-color: var(--c-blue-fg); }
.detail-head.clr-violet  { background: var(--c-violet-bg);  border-left-color: var(--c-violet-fg); }
.detail-head.clr-emerald { background: var(--c-emerald-bg); border-left-color: var(--c-emerald-fg); }
.detail-head.clr-amber   { background: var(--c-amber-bg);   border-left-color: var(--c-amber-fg); }
.detail-head.clr-slate   { background: var(--c-slate-bg);   border-left-color: var(--c-slate-fg); }
.detail-head.clr-rose    { background: var(--c-rose-bg);    border-left-color: var(--c-rose-fg); }
.detail-head.clr-teal    { background: var(--c-teal-bg);    border-left-color: var(--c-teal-fg); }
.detail-head.clr-indigo  { background: var(--c-indigo-bg);  border-left-color: var(--c-indigo-fg); }
.detail-head.clr-pink    { background: var(--c-pink-bg);    border-left-color: var(--c-pink-fg); }
.detail-head.clr-lime    { background: var(--c-lime-bg);    border-left-color: var(--c-lime-fg); }
.detail-head.clr-gold    { background: var(--c-gold-bg);    border-left-color: var(--c-gold-fg); }
.detail-head.clr-orange  { background: var(--c-orange-bg);  border-left-color: var(--c-orange-fg); }

/* The session/talk id is the page title in the top bar for detail views
   (see pageTitleFor), so the detail head doesn't render it again — no chip
   class is needed here. */
/* A subscript in a title (see titleHtml): small, and set so that it does not
   push its line apart from the next. */
.bubble-title sub, .dh-title sub {
  font-size: .72em; line-height: 0;
  position: relative; vertical-align: baseline; bottom: -.22em;
}
.dh-title {
  margin: 0 0 6px;
  font-size: calc(18px * var(--fs)); line-height: 1.3; font-weight: 700;
}
.dh-meta {
  font-size: calc(12.5px * var(--fs)); color: var(--muted);
  margin-top: 2px;
}
.dh-meta strong { color: var(--text); font-weight: 600; }
/* The time and the room of a detail head each start with a small symbol,
   a clock and a pin, in the line's own grey. The symbol sits in the
   line's indent, so a line that wraps stays clear of it. */
.dh-meta.dh-sym {
  padding-left: calc(1.15em + 6px);
  text-indent: calc(-1.15em - 6px);
}
.dh-meta.dh-sym > * { text-indent: 0; }
.dh-meta.dh-sym > .dh-ic {
  display: inline-block; width: 1.15em; height: 1.15em;
  margin-right: 6px; vertical-align: -.2em; opacity: .85;
}
.dh-ic svg { display: block; width: 100%; height: 100%; }
.dh-add {
  /* Detail-head add/remove circle. Same construction as .schedule-btn: a
     bar-drawn +/- (perfectly centered, font-metric-independent) on a circle
     that shrink-scales via --sp. --dh-d is the diameter; bars derive from it. */
  --dh-d: calc(38px * var(--sp));
  position: absolute; top: calc(12px * var(--sp)); right: calc(12px * var(--sp));
  width: var(--dh-d); height: var(--dh-d);
  border-radius: 50%;
  background: rgba(255,255,255,.55);
  color: var(--text);
  display: block;
}
.dh-add::before,
.dh-add::after {
  content: "";
  position: absolute; top: 50%; left: 50%;
  background: currentColor;
  border-radius: 1px;
}
.dh-add::before {                    /* horizontal bar (− and +'s crossbar) */
  width: calc(var(--dh-d) * 0.42); height: calc(var(--dh-d) * 0.066);
  transform: translate(-50%, -50%);
}
.dh-add::after {                     /* vertical bar (plus only) */
  width: calc(var(--dh-d) * 0.066); height: calc(var(--dh-d) * 0.42);
  transform: translate(-50%, -50%);
}
.dh-add.added::after { display: none; }   /* scheduled => minus */
@media (prefers-color-scheme: dark) {
  .dh-add { background: rgba(255,255,255,.14); }
}
.dh-add.added { background: var(--accent); color: white; }
/* A talk on the schedule only through its session: − on the plain circle
   (see .bubble.added.implicit). */
.dh-add.added.implicit {
  background: rgba(255,255,255,.55); color: var(--text);
  box-shadow: inset 0 0 0 var(--g-ring-thin) var(--accent-faint);
}
@media (prefers-color-scheme: dark) {
  .dh-add.added.implicit { background: rgba(255,255,255,.14); }
}
.dh-add:active { transform: scale(.92); }
/* A hidden talk's or session's header card says so, on a line of its own
   under the date and room. It is a label only: the item is shown again from
   the menu that holding its + opens (see hiddenTag). */
.dh-hidden {
  display: flex; align-items: center; gap: 5px;
  width: max-content; max-width: 100%;
  margin-top: 8px; padding: 2px 0;
  color: var(--accent);
  font-size: calc(12px * var(--fs)); font-weight: 600;
  text-align: left;
}
.dh-hidden svg { font-size: calc(15px * var(--fs)); flex: 0 0 auto; }

/* The menu that holding a + opens (see openAddMenu): add or remove, and hide
   or show again. The backdrop covers the page, so the next tap anywhere
   else only closes the menu. */
/* The backdrop only holds the menu and takes no presses itself, so with a
   menu open the bars' buttons still work and the list still scrolls. Any
   press outside the menu puts it away (see the handlers after
   openItemMenuByKey). */
.add-menu-backdrop { position: fixed; inset: 0; z-index: 120; pointer-events: none; }
.add-menu-backdrop > .add-menu { pointer-events: auto; }
.add-menu {
  position: fixed;
  min-width: 190px;
  padding: 4px;
  border-radius: var(--radius-base);
  background: var(--surface-2);
  border: 1px solid var(--line);
  box-shadow: 0 10px 28px rgba(0,0,0,.35);
}
.add-menu button {
  display: flex; align-items: center; gap: 10px;
  width: 100%;
  padding: 10px 12px;
  border-radius: calc(var(--radius-base) - 3px);
  color: var(--text);
  font-size: calc(14px * var(--fs));
  text-align: left;
  white-space: nowrap;
}
.add-menu button svg { font-size: calc(17px * var(--fs)); flex: 0 0 auto; color: var(--muted); }
.add-menu button:hover, .add-menu button:active { background: var(--accent-soft); }
.add-menu button.off { color: var(--muted); }
/* The line the keyboard is on (see the menu's keys, by openAddMenu). */
.add-menu button.cur { background: var(--accent-soft); }
.add-menu button.swap-item.cur {
  filter: brightness(1.15);
  box-shadow: inset 0 0 0 2px var(--accent);
}
/* "Add in place of:" and, under it, what would be taken off the schedule
   (see openAddMenu). Each of those is a small bubble, in the item's colour,
   that says what its bubble says, less the place and time: the title on up
   to two lines, and the speaker line, cut short where it is too long. Like a
   bubble, a tap on it opens the item. They start under the line's text. */
.add-menu { max-width: min(340px, calc(100vw - 16px)); max-height: calc(100vh - 16px); overflow-y: auto; }
.add-menu button.swap { padding-bottom: 6px; }
.add-menu button.swap-item {
  --swap-in: calc(22px + 17px * var(--fs));
  display: block;
  width: calc(100% - var(--swap-in) - 8px);
  margin: 0 8px 5px var(--swap-in);
  padding: 6px 9px;
  border-left: 3px solid transparent;
  border-radius: 8px;
  white-space: normal;
}
.add-menu button.swap-item:hover, .add-menu button.swap-item:active { filter: brightness(1.15); }
.add-menu .swap-title {
  font-size: calc(13px * var(--fs)); line-height: 1.25; font-weight: 600;
  overflow: hidden;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  opacity: .92;
}
.add-menu .swap-sub {
  display: block; margin-top: 1px;
  font-size: calc(12px * var(--fs)); color: var(--muted);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  opacity: .92;
}
/* No text to select and no callout on the circles a hold acts on, nor on the
   menu and the backdrop that are under the finger once the hold has opened
   them: a touch browser's own long press comes at about the same moment, and
   on anything selectable it selects the nearest text it can find. */
.schedule-btn, .dh-add, .add-menu-backdrop, .add-menu, .add-menu button {
  -webkit-touch-callout: none; -webkit-user-select: none; user-select: none;
}
/* The line under the list of hidden items that says how to show one again. */
.hidden-hint {
  margin: 18px 4px 0;
  font-size: calc(12px * var(--fs));
  color: var(--muted);
  text-align: center;
}

.section-title {
  font-size: calc(13px * var(--fs)); font-weight: 700;
  letter-spacing: .01em;
  color: var(--muted);
  margin: 18px 2px 6px;
}
/* In a Session detail the header is immediately followed by the talk
   list (no "Talks" heading, and — since each talk now carries its time
   inline — no between-bubble time-headers either). The default 16px
   detail-head bottom margin leaves an awkwardly large gap above the
   first talk, so tighten it to bring the talks up under the header. */
body[data-active-view="session-detail"] .detail-head {
  margin-bottom: 6px;
}
/* A session's or talk's own view starts level with the rule the lists' day
   rows draw under the top bar (--day-rule, measured from a list by
   updateStickyHeaders; the fallback is where it falls at the default type
   size), so the head card's top edge takes that rule's place. The scroller
   itself starts there (a margin, not padding), so what scrolls up is cut off
   at that same height and never runs up behind the title. */
body[data-active-view="session-detail"] #content,
body[data-active-view="talk-detail"] #content {
  margin-top: var(--day-rule, calc(2.5px + 8.75px * var(--fs)));
  padding-top: 0;
}

/* ── Sessions list: inline expansion ──────────────────────────────────
   A session bubble in the Sessions list toggles open in place. The bubble
   itself fills with the session's full detail (date, tags, presider,
   details), and its talk bubbles render directly beneath it. No separate
   indented header card. */

/* The expansion container holds only the talk bubbles for one open session.
   The left padding is the single source of the nesting indent (and the
   gutter the connector spine drops through) — talks must NOT also carry a
   margin-left or they'd be double-indented. With it a talk's text sits
   under the session's text (see .sess-handle). Kept in sync with
   the talk margin-left used in the detail / Me views. */
.session-expansion {
  margin: 0 0 calc(var(--g-gap) * var(--sp)) 0;
  padding-left: calc(var(--g-indent) * var(--sp));
  position: relative;
}

.author-line {
  font-size: calc(14px * var(--fs)); line-height: 1.55;
  margin: 0 2px;
}
.author-line .aff {
  font-size: calc(9.5px * var(--fs)); font-weight: 600;
  color: var(--muted);
  margin-left: 1px;
  letter-spacing: .01em;
}

/* Tappable people-search affordance on author and presider names. Kept
   visually light (a pale hairline, set a little below the text) so the
   author line still reads as prose; the speaker keeps its solid bold
   underline on top. */
.author-name.clickable,
.presider-name.clickable,
.presider-aff.clickable {
  cursor: pointer;
  text-decoration: underline solid var(--link-line);
  text-decoration-thickness: 1px;
  text-underline-offset: 3px;
  -webkit-tap-highlight-color: var(--accent-soft);
}
/* Separator between co-presiders. A little breathing room on each side of the
   bar (plain spaces in HTML collapse, so the gap is set here) and a touch
   dimmer so the names read as the content. The "|" glyph sits low (cap-height
   on top, below the baseline at the bottom); nudge it up so it straddles the
   text more symmetrically. */
.presider-sep {
  display: inline-block;
  margin: 0 0.45em;
  color: var(--muted);
  transform: translateY(-0.08em);
}
.author-name.clickable:hover,
.author-name.clickable:active,
.presider-name.clickable:hover,
.presider-name.clickable:active,
.presider-aff.clickable:hover,
.presider-aff.clickable:active {
  color: var(--accent);
  text-decoration-color: var(--accent);
}
/* The speaker among the authors is bold-underlined; keep that styling
   dominant but still show it's tappable. */
.author-name.speaker {
  text-decoration: underline solid var(--text);
  text-decoration-thickness: 1.5px;
  text-underline-offset: 2px;
}
.author-name.speaker:hover,
.author-name.speaker:active {
  text-decoration-color: var(--accent);
}

/* Banner atop a temporary click-search results view, naming what was
   tapped to get here. */
.click-search-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 4px 2px 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
}
/* The kind pill and the query, on one baseline; centred as a row on the
   add-all circle beside them. */
.click-search-banner .csb-text {
  display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap;
  flex: 1 1 auto; min-width: 0;
}
.click-search-banner .csb-kind {
  font-size: calc(11px * var(--fs));
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .04em;
  color: var(--accent);
  background: var(--accent-soft);
  padding: 2px 8px;
  border-radius: calc(var(--g-pill-r) * var(--fs));
}
.click-search-banner .csb-query {
  font-size: calc(15px * var(--fs));
  font-weight: 600;
  color: var(--text);
}
/* "Add all" / "Remove all" of a search (makeAddAllButton), at the right of
   the top bar: text in the style of Back at the left, at the same height.
   (Text and out of the list's way, so that it is not pressed by accident.)
   Like Back, its type is a size under the heading's, and it is pressed
   anywhere in the stretch of bar it takes up: the bar's full height, and out
   to the bar's right edge (the slot's own 8px of padding is taken back). */
.add-all-btn {
  height: calc(var(--top-h) - 2 * var(--g-top-lift));
  padding: 0 14px 0 12px; margin-right: -8px;
  font-size: calc(15px * var(--fs));
  color: var(--accent);
  display: flex; align-items: center;
  white-space: nowrap;
}
.add-all-btn:active { opacity: .6; }
/* A tapped name's or institution's results have it as the title, between
   Back and "Add all": on one line, cut short if it is long (the line under
   the bar has it in full). */
body[data-active-view="search-results"] #page-title {
  min-width: 0;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}

/* A real ordered list: the browser draws the "1." markers and handles the
   hanging indent / baseline alignment natively (list-style-position: outside),
   so numbers sit on the text baseline and wrapped lines align under the text —
   no manual gutter. The marker inherits the text's font and color. padding-left
   reserves room for the marker (incl. two-digit indices). */
.inst-list {
  margin: 0;
  padding-left: 22px;
  list-style-position: outside;
}
.inst-list li {
  font-size: calc(13px * var(--fs));
  line-height: 1.45;
  color: var(--text);
  padding: 3px 0;
}
.inst-list li::marker {
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
.inst-list li.clickable {
  cursor: pointer;
  border-radius: 6px;
  -webkit-tap-highlight-color: var(--accent-soft);
}
.inst-list li.clickable:hover,
.inst-list li.clickable:active {
  background: var(--accent-soft);
}
/* An affiliation that has a short name is a link: a tap on its row searches
   for everyone from there. It carries the same hairline as a name or a room
   that can be tapped. */
.inst-list li.clickable .inst-long {
  text-decoration: underline solid var(--link-line);
  text-decoration-thickness: 1px;
  text-underline-offset: 3px;
}

/* A talk's Abstract and a session's Details: flowing prose, set justified. */
.abstract-body {
  font-size: calc(14px * var(--fs)); line-height: 1.5;
  margin: 0;
  white-space: pre-wrap;
  text-align: justify;
}

/* ── Notes box (in session/talk detail views) ───────────────────── */
.notes-section { margin-top: 18px; }
/* Me-page section headings (the general-conference Notes heading and the
   Settings heading below it) read exactly like the day headers above them. A
   plain .section-title looks dim on the Me page only because the connector SVG
   overlay (position:absolute, z-index:0) paints a blurred page-colored layer
   OVER static content, dimming anything beneath it — which is why .date-header
   is explicitly lifted to z-index:1 there. The colour/size/weight already match
   .date-header (both use --muted, the same size and weight); the missing piece is
   the z-index lift, so add just that. */
.section-title.section-title--bright {
  position: relative;
  z-index: 1;
  /* Me's three headings (Notes, Conference Settings, About) are centred, as
     what is under the last two is. */
  text-align: center;
}
/* Me's "Notes" is centred in its row too, with "Copy all" still at the
   right: equal side tracks, the label in the middle one. */
.section-title--bright.notes-head {
  display: grid; grid-template-columns: 1fr auto 1fr;
}
.section-title--bright.notes-head > span:first-child { grid-column: 2; }
.section-title--bright.notes-head > .notes-copy-all { grid-column: 3; justify-self: end; }
.notes-textarea {
  display: block;
  width: 100%;
  min-height: 50px;
  padding: 10px 12px;
  font: inherit;
  font-size: calc(14px * var(--fs));
  line-height: 1.45;
  color: var(--text);
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  resize: none;            /* sized via JS to fit content */
  outline: none;
  -webkit-user-select: text; user-select: text;
  box-sizing: border-box;
  transition: border-color .15s ease, background .15s ease;
}
.notes-textarea::placeholder { color: var(--muted); opacity: .75; }
.notes-textarea:focus {
  border-color: var(--accent);
  background: var(--surface);
}
/* Taller variant for the page-level "general conference notes" box. The
   min-height (~4 lines of text + padding) holds even after JS autosizing, so
   the box starts at four lines. */
.notes-textarea--tall { min-height: 104px; }

/* ── Delay row (in the head card of a Session or Talk view) ───────────
   The time line of the head card is a link (see appendWhereWhen); tapping it
   opens this row under it: a muted label, a small minutes input, and a unit.
   Deliberately understated — it's for when a session is running behind, not
   a primary action, so it reads like fine print. */
.dh-time.clickable {
  cursor: pointer;
  text-decoration: underline solid var(--link-line);
  text-decoration-thickness: 1px;
  text-underline-offset: 3px;
  -webkit-tap-highlight-color: var(--accent-soft);
}
.dh-time.clickable:hover,
.dh-time.clickable:active,
.dh-time.clickable[aria-expanded="true"] {
  color: var(--accent);
  text-decoration-color: var(--accent);
}
/* How far the time has been moved from the program's, after the time. */
.dh-shift { color: var(--accent); font-weight: 600; white-space: nowrap; }
.dh-delay {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  margin-top: 8px;
  font-size: calc(12px * var(--fs));
  color: var(--muted);
  cursor: default;          /* the card around it is a Back control; this is not */
}
.dh-delay[hidden] { display: none; }
.dh-delay label { white-space: nowrap; }

/* A hidden item that is listed all the same (on the Me schedule, in its
   session's agenda) is dimmed; on the page of hidden items it is not. */
.bubble.hidden-item { opacity: .45; }
.hidden-list .bubble.hidden-item { opacity: 1; }
.delay-input {
  /* The head card switches text selection off; a field needs it. */
  -webkit-user-select: text; user-select: text;
  width: 3em;
  padding: 4px 6px;
  font: inherit;
  font-size: calc(13px * var(--fs));
  text-align: right;
  color: var(--text);
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  outline: none;
  box-sizing: border-box;
  transition: border-color .15s ease, background .15s ease;
}
.delay-input:focus {
  border-color: var(--accent);
  background: var(--surface);
}
/* Hide the native number-spinner arrows — the value is typed (or set via the
   step keys), so the up/down stepper buttons are just visual clutter. */
.delay-input::-webkit-outer-spin-button,
.delay-input::-webkit-inner-spin-button {
  -webkit-appearance: none;
  margin: 0;
}
.delay-input { -moz-appearance: textfield; appearance: textfield; }
.delay-unit { white-space: nowrap; }

/* ── Sticky scroll indicator (current date + time) ─────────────────── */
#scroll-indicator {
  /* A flex child between the top bar and #content: when shown it takes its own
     row, so #content naturally sits below it (no body padding hack needed as
     in the old fixed-position layout). flex:0 0 auto holds its height. */
  flex: 0 0 auto;
  height: var(--ind-h);
  display: none;
  align-items: center; justify-content: flex-start;
  padding: 0 16px;
  background: var(--surface-2);
  border-bottom: 1px solid var(--line);
  /* Match .time-header so it reads as the same kind of label. */
  font-size: calc(13px * var(--fs)); font-weight: 600;
  color: var(--text);
  z-index: 28;
  -webkit-user-select: none; user-select: none;
}
#scroll-indicator .sep {
  color: var(--muted);
  margin: 0 8px;
}
body.has-indicator #scroll-indicator { display: flex; }
/* What the page shows until the app has started. The app draws everything
   by script, so wherever its script does not run there would be empty bars
   and nothing else; this covers them and says what to do. It is ordinary
   content, not <noscript>: a viewer that quietly refuses to run scripts (a
   file preview inside another app) still tells the page that scripting is on,
   and <noscript> stays hidden there.
     - No script ran at all (no .js on <html>): shown at once.
     - Scripts run: held back, since the app is about to draw over it. It
       shows at once if the start fails with an error (.start-failed), and
       after ten seconds if nothing has happened.
     - The app removes it as the last thing its script does. */
.start-note {
  position: fixed; top: 0; right: 0; bottom: 0; left: 0; z-index: 1000;
  background: var(--bg); color: var(--text);
  overflow: auto;
  padding: calc(22px + env(safe-area-inset-top, 0px)) 24px 24px;
  text-align: center; font-size: 15px; line-height: 1.5;
}
.js .start-note { visibility: hidden; animation: start-note-late 0s linear 10s forwards; }
.js.start-failed .start-note { visibility: visible; animation: none; }
@keyframes start-note-late { to { visibility: visible; } }
.start-note > * { max-width: 26em; margin-left: auto; margin-right: auto; }
.start-note h1 { margin-top: 0; margin-bottom: 2px; font-size: 22px; font-weight: 600; letter-spacing: .01em; }
.start-note .sn-conf { margin-top: 0; margin-bottom: 18px; color: var(--muted); }
.start-note p { margin-top: 0; margin-bottom: 14px; }
.start-note ul { list-style: none; padding: 0; margin-top: 0; margin-bottom: 0; }
.start-note li { margin: 0 0 12px; }
.start-note li span { display: block; color: var(--muted); }
.start-note a { color: var(--accent); overflow-wrap: anywhere; }
/* ── Types filter panel ────────────────────────────────────────────── */
/* The bottom bar's three buttons, in the look of the buttons under Conference
   Settings (.me-action-btn), sized for the bar. The bar reads "Filter: Past,
   Days, Types", and .on (orange) means the same on each: it is filtering
   something out. Past is a one-tap toggle (what is over is left out of the
   lists, and a toast says which way it went, since "Filter: Past" alone
   could be read either way); Days and Types open the Days sheet and the Types panel, and
   light up once a day or a type is filtered out. */
.bar-btn {
  display: inline-flex; align-items: center; justify-content: center;
  height: calc(28px * var(--fs)); padding: 0 12px;
  margin-left: 6px;
  border-radius: var(--radius-base);
  background: var(--surface-2);
  color: var(--muted);
  border: 1px solid var(--line);
  font-size: calc(13px * var(--fs)); font-weight: 600;
  white-space: nowrap;
  -webkit-tap-highlight-color: var(--accent-soft);
}
.bar-btn:active, .bar-btn.on {
  background: var(--accent-soft); border-color: var(--accent); color: var(--accent);
}

/* Date-range sheet. Reuses .sheet-overlay / .sheet-card / .sheet-btns
   from the sync sheet so the visual is consistent. The days are one slider:
   a track with a stop for each conference day and a handle at each end of
   the range; under it, the hour the first day starts from and the hour the
   last day runs until. */
.dr-range { margin: 14px 0 4px; }
/* The whole block takes the press, the day names under the track included,
   so a tap on a name moves the nearer handle there. */
.dr-slider {
  touch-action: none;
  -webkit-user-select: none; user-select: none;
  cursor: pointer;
}
.dr-track { position: relative; height: 32px; }
.dr-track::before {
  content: ""; position: absolute; left: 0; right: 0; top: 14px;
  height: 4px; border-radius: 2px; background: var(--line);
}
.dr-fill { position: absolute; top: 14px; height: 4px; background: var(--accent); }
.dr-stop {
  position: absolute; top: 14px; width: 4px; height: 4px; margin-left: -2px;
  border-radius: 50%; background: var(--muted); opacity: .7;
}
.dr-stop.on { background: var(--surface); opacity: .9; }
.dr-knob {
  position: absolute; top: 4px; width: 24px; height: 24px; margin-left: -12px;
  padding: 0; border-radius: 50%;
  background: var(--surface); border: 2px solid var(--accent);
  box-shadow: 0 1px 4px rgba(0,0,0,.35);
  cursor: grab;
}
.dr-knob:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.dr-scale { display: flex; font-size: calc(11px * var(--fs)); color: var(--muted); }
.dr-scale span { flex: 1; min-width: 0; text-align: center; white-space: nowrap; }
.dr-scale span.on { color: var(--accent); font-weight: 600; }
/* "Mon from 2 PM" at the left, "Tue until 6 PM" at the right: each hour is
   a menu drawn as a link. */
.dr-trim {
  display: flex; justify-content: space-between; align-items: center;
  margin-top: 6px;
  font-size: calc(13px * var(--fs)); color: var(--muted);
}
.dr-trim label { display: inline-flex; align-items: center; gap: 5px; }
.dr-trim-pick { position: relative; display: inline-flex; }
.dr-trim-pick::after {
  content: ""; position: absolute; right: 1px; top: 50%; margin-top: -2px;
  border: 4px solid transparent; border-top-color: var(--accent); border-bottom: 0;
  pointer-events: none;
}
.dr-trim select {
  -webkit-appearance: none; appearance: none;
  background: none; border: 0; margin: 0;
  padding: 9px 14px 9px 0;
  color: var(--accent);
  font: inherit; font-weight: 600;
}
.dr-trim select option { background: var(--surface); color: var(--text); font-weight: 400; }
/* The Days sheet's top row: its title, and "Whole conference" across from it. */
.dr-head { display: flex; justify-content: space-between; align-items: baseline; gap: 16px; }
.dr-hours-link {
  background: none; border: 0; padding: 4px 0;
  color: var(--accent);
  font-size: calc(12px * var(--fs));
}
#types-panel {
  position: fixed;
  left: 0; right: 0;
  bottom: calc(var(--tab-h) + var(--safe-bottom) + var(--bot-h));
  background: var(--surface);
  border-top: 1px solid var(--line);
  box-shadow: 0 -8px 24px rgba(0,0,0,.08);
  max-height: 55vh;
  overflow-y: auto;
  z-index: 19;
  /* Closed = display:none, so the panel is not laid out or painted AT ALL and
     therefore can never peek above the bottom bars during a scroll repaint
     (the earlier translateY/visibility approach still occupied layout and a
     short panel's slide-down didn't always clear the visible area). The
     trade-off is that display can't be transitioned, so there's no slide-OUT
     animation — closing is instant. Opening still animates: .open is displayed
     and slides up from translateY(110%) to 0 via the keyframe below. */
  display: none;
  padding: 8px 12px 12px;
}
#types-panel.open {
  display: block;
  animation: types-slide-up .22s ease;
}
@keyframes types-slide-up {
  from { transform: translateY(110%); }
  to   { transform: translateY(0); }
}
.types-row {
  display: flex; align-items: center; gap: 10px;
  padding: 9px 4px;
  border-bottom: 1px solid var(--line);
  font-size: calc(14px * var(--fs));
  cursor: pointer;
}
.types-row:last-child { border-bottom: none; }
.types-row .swatch {
  width: 14px; height: 14px;
  border-radius: 4px;
  flex: 0 0 14px;
  border: 1px solid rgba(0,0,0,.1);
}
.types-row .label { flex: 1; }
.types-row .count { color: var(--muted); font-size: calc(12px * var(--fs)); }
.types-row input[type=checkbox] {
  width: 18px; height: 18px;
  accent-color: var(--accent);
  flex: 0 0 18px;
}
.types-row.off { opacity: .55; }

/* ── Bottom controls + tab bar ─────────────────────────────────────── */
#bottom-controls {
  flex: 0 0 auto;
  touch-action: none;   /* see #topbar — keep bar drags from panning the page */
  height: var(--bot-h);
  background: rgb(246,246,244);
  border-top: 1px solid var(--line);
  display: flex; align-items: center; justify-content: center;
  font-size: calc(13px * var(--fs)); color: var(--muted);
  z-index: 20;
}
@media (prefers-color-scheme: dark) {
  #bottom-controls { background: rgb(17,17,17); }
}
#bottom-controls[hidden] { display: none !important; }
/* "Filter:" leads the row; the buttons after it say what. */
#show-me-label { padding: 6px 0 6px 12px; white-space: nowrap; }
/* When the bar overflows the screen (large text), fitBottomControls adds
   .compact, which drops the "Filter:" prefix to reclaim width. */
#bottom-controls.compact #show-me-label { display: none; }

#tabbar {
  flex: 0 0 auto;
  touch-action: none;   /* see #topbar — drags on the tab bar must not pan/toggle chrome */
  height: calc(var(--tab-h) + var(--safe-bottom));
  padding-bottom: var(--safe-bottom);
  background: var(--surface);
  border-top: 1px solid var(--line);
  display: grid; grid-template-columns: repeat(4, 1fr);
  z-index: 25;
}
.tab-btn {
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 2px;
  font-size: calc(11px * var(--fs));
  color: var(--muted);
  height: 100%;
}
/* The tab icons are drawn, not taken from a font: as characters each device
   showed its own font's version of them, so they differed between browsers. */
.tab-btn .glyph {
  font-size: calc(19px * var(--fs)); line-height: 1;
  display: flex;
}
.tab-btn .glyph svg { width: 1em; height: 1em; display: block; }
.tab-btn.active { color: var(--accent); }
.tab-btn:active { background: var(--accent-soft); }

/* ── Toast ─────────────────────────────────────────────────────────── */
.toast {
  position: fixed; left: 50%; bottom: calc(var(--tab-h) + var(--safe-bottom) + var(--bot-h) + 16px);
  transform: translate(-50%, 10px);
  background: var(--text);
  color: var(--bg);
  padding: 10px 16px;
  border-radius: var(--radius);
  font-size: calc(13px * var(--fs));
  opacity: 0;
  transition: opacity .25s ease, transform .25s ease;
  z-index: 100;
  /* As wide as its text, up to the screen: placed at left:50%, it would
     otherwise wrap at half the screen's width. */
  width: max-content;
  max-width: calc(100vw - 32px);
  text-align: center;
}
.toast.show {
  opacity: .96;
  transform: translate(-50%, 0);
}
/* The Undo under a message that has one (see flashToast): a word in the
   accent colour. The message is the page's colours inverted, so the accent
   is the other theme's. */
.toast.has-act { pointer-events: auto; padding-bottom: 3px; }
.toast-act {
  display: block; margin: 0 auto;
  padding: 5px 22px 7px;
  background: none; border: 0;
  color: #ff8c5c; font: inherit; font-weight: 600;
  cursor: pointer;
}
@media (prefers-color-scheme: dark) {
  .toast-act { color: #d6541c; }
}

/* ── Sync sheet (copy/paste fallback) ──────────────────────────────── */
.sheet-overlay {
  position: fixed; inset: 0;
  background: rgba(0,0,0,.45);
  z-index: 110;
  display: flex;
  align-items: flex-end;
  justify-content: center;
  padding: 16px;
  padding-bottom: calc(16px + var(--safe-bottom));
  animation: sheet-fade .15s ease;
}
@media (min-width: 520px) {
  .sheet-overlay { align-items: center; }
}
@keyframes sheet-fade { from { opacity: 0 } to { opacity: 1 } }
@keyframes sheet-rise {
  from { transform: translateY(20px); opacity: .6; }
  to   { transform: translateY(0);    opacity: 1; }
}
.sheet-card {
  background: var(--surface);
  border-radius: var(--radius);
  padding: 16px;
  width: 100%;
  max-width: 420px;
  box-shadow: 0 12px 36px rgba(0,0,0,.32);
  animation: sheet-rise .18s ease;
}
.sheet-title {
  font-size: calc(16px * var(--fs)); font-weight: 700; margin: 0 0 4px;
}
.sheet-hint {
  font-size: calc(13px * var(--fs)); color: var(--muted); margin: 0 0 10px;
}
.sheet-textarea {
  width: 100%; min-height: 90px;
  padding: 10px 12px;
  font: calc(12px * var(--fs))/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  background: var(--surface-2);
  color: var(--text);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  resize: none;
  -webkit-user-select: text; user-select: text;
  word-break: break-all;
}
.sheet-textarea:focus { outline: 2px solid var(--accent); outline-offset: -2px; }
.sheet-btns {
  display: flex; gap: 8px; justify-content: flex-end;
  margin-top: 12px;
}
.sheet-btn {
  height: 38px; padding: 0 16px;
  border-radius: var(--radius);
  font: 600 14px inherit;
  -webkit-tap-highlight-color: transparent;
}
.sheet-btn-cancel { color: var(--muted); }
.sheet-btn-cancel:active { background: var(--surface-2); }
.sheet-btn-primary { background: var(--accent); color: #fff; }
.sheet-btn-primary:active { filter: brightness(.92); }
.sheet-btn-danger { background: var(--conflict-line); color: #fff; }
.sheet-btn-danger:active { filter: brightness(.92); }

/* ── Synced line and export-icon Copy/Share toggle (Me Settings) ─────
   One row (appendSyncRow): when the schedule was last synced, and, when the
   device has a share sheet (navigator.share), a small segmented toggle of
   the Copy and Share icons that picks which of the two the Me header shows
   beside Paste. Local-only setting. */
.sync-row {
  margin: 20px auto 0;
  display: flex; align-items: center; justify-content: center; gap: 14px;
}
.sync-note { font-size: 13px; color: var(--muted); }
.seg {
  display: inline-flex;
  border: 1px solid var(--line); border-radius: var(--radius-base);
  overflow: hidden;
}
.seg .seg-btn {
  display: inline-flex; align-items: center;
  padding: 8px 14px;
  font-size: 13px; color: var(--text); background: var(--surface-2);
  border-right: 1px solid var(--line);
  -webkit-tap-highlight-color: transparent;
}
.seg .seg-btn svg { display: block; width: 18px; height: 18px; }
.seg .seg-btn:last-child { border-right: 0; }
.seg .seg-btn.active { background: var(--accent); color: #fff; }
@media (hover: hover) { .seg .seg-btn:not(.active):hover { background: var(--accent-soft); } }

/* ── Wide-screen two-pane layout ───────────────────────────────────────
   On wide screens (desktops/laptops) we show TWO panes side by side:

     - LEFT pane  : the normal single-pane app, but limited to the
                    Sessions / Talks / Search tabs in its bottom tab bar.
                    Keeps the top bar, Back, Types panel, scroll
                    indicator, and its (now 3-button) tab bar — all
                    clipped to the left column.
     - RIGHT pane : a permanently-affixed "Me" pane (#me-pane), fixed to
                    the right edge and always visible. It has its OWN
                    bottom tab bar (#me-tabbar) containing a single,
                    permanently-active "Me" button — visually continuous
                    with the left tab bar — plus its own scrollable
                    content (#me-content) rendered by renderMePane().

   Two things span the FULL width across BOTH panes:
     - the "Show past / Days / Types" controls bar (#bottom-controls),
       which now applies to whatever the LEFT pane is showing and sits
       above both tab bars; and
     - the bottom tab-bar band itself (left #tabbar + right #me-tabbar
       together read as one continuous bar).

   The pane width (--me-w) defaults to one third of the viewport and is
   user-adjustable via a drag handle on the pane's left edge; the chosen
   width is persisted (and synced) — see applyMeWidth()/state.meWidth.

   #me-pane is hidden entirely on narrow screens (the phone layout is
   unchanged — Me stays a normal bottom tab there). */
:root {
  /* Default: one third of the viewport. JS overrides this inline on
     <html> from saved state, and clamps it to a sensible range. */
  --me-w: 33.3333vw;
  /* Width of the draggable divider's hit area. */
  --me-grip: 10px;
}

@media __WIDE_QUERY__ {
  /* The base (narrow) layout makes the chrome flex children of an app-shell
     column. The wide layout instead uses explicit fixed positioning (it needs
     to clip the left column at the Me-pane edge and let the controls bar span
     both panes), so re-establish position:fixed and the viewport anchors here
     for each piece that the narrow layout had turned into a flex child. */
  #topbar {
    position: fixed; top: 0; left: 0;
  }
  #scroll-indicator {
    position: fixed; top: calc(var(--top-h) - var(--tuck) + var(--safe-top)); left: 0;
  }
  #tabbar {
    position: fixed; bottom: 0; left: 0;
  }

  /* Left-column fixed chrome stops at the pane's left edge.
     NOTE: #bottom-controls is intentionally NOT clipped — it spans the
     full width across both panes (see below). */
  #topbar,
  #scroll-indicator,
  #types-panel { right: var(--me-w); }

  /* The left tab bar fills the area to the left of the Me pane. The Me
     pane's own tab bar (#me-tabbar) fills the pane width, so the two
     together look like one continuous bottom bar. */
  #tabbar {
    right: var(--me-w);
    grid-template-columns: repeat(3, 1fr);
  }
  /* Hide the Me button in the LEFT tab bar — Me lives in the right
     pane's tab bar now. (switchTab also refuses to select it on wide
     screens, guarding restored state / deep links.) */
  #tabbar .tab-btn[data-tab="me"] { display: none; }

  /* The shared controls bar spans the FULL width across both panes and
     sits just above the tab-bar band. Raised above the Me pane so it
     paints across it. */
  #bottom-controls {
    position: fixed;
    bottom: calc(var(--tab-h) + var(--safe-bottom));
    left: 0; right: 0;
    z-index: 26;
  }

  /* The left content column stops short of the Me pane. */
  body { padding-right: var(--me-w); }

  /* On wide screens the LEFT pane owns its own scrollbar so it renders at
     the RIGHT EDGE OF THE LEFT PANE (just left of the Me pane) rather than
     at the far edge of the viewport (to the right of the Me pane, which is
     where the window scrollbar would otherwise sit). To do that we turn
     #content into a fixed scroll container occupying the left region —
     between the top chrome (top bar + optional scroll indicator) and the
     bottom controls/tab-bar band — and scroll IT instead of the window.

     snapshotScroll()/render() redirect scroll save+restore to this element
     when isWide() (window.scrollY is meaningless once the body no longer
     scrolls). The scroll indicator and connector SVGs already use
     viewport-relative rects / scrollHeight, so they keep working unchanged.

     The body's own vertical padding (top/bottom) is zeroed here since the
     fixed #content is positioned explicitly; padding-right (the Me-pane
     gutter) is preserved by the rule above. */
  body {
    /* The wide layout uses its own fixed-position scheme (below), not the
       narrow app-shell flex column, so revert body to a normal block box.
       position:static undoes the narrow layout's position:fixed pin. */
    position: static;
    display: block;
    height: auto;
    inset: auto;
    padding-top: 0;
    padding-bottom: 0;
    overflow: hidden;            /* window itself no longer scrolls */
  }
  #content {
    position: fixed;
    top: calc(var(--top-h) - var(--tuck) + var(--safe-top));
    left: 0;
    right: var(--me-w);          /* stop at the Me pane's left edge */
    bottom: calc(var(--bot-h) + var(--tab-h) + var(--safe-bottom));
    overflow-y: auto;
    overflow-x: hidden;
    /* min-height was for window-flow; in a fixed scroller it would force a
       phantom scroll, so drop it back to auto here. */
    min-height: 0;
  }
  /* When the scroll indicator is showing it occupies a strip just below the
     top bar; push the scroll container down so content doesn't hide under
     it (mirrors the narrow-screen body.has-indicator padding-top bump). */
  body.has-indicator #content {
    top: calc(var(--top-h) - var(--tuck) + var(--safe-top) + var(--ind-h));
  }

  /* The permanently-affixed Me pane. It stops at the top of the shared
     controls bar so that bar shows through full-width beneath it; the
     pane's own tab bar lives in the band below the controls bar. */
  #me-pane {
    position: fixed;
    top: 0; right: 0; bottom: 0;
    width: var(--me-w);
    display: flex;
    flex-direction: column;
    background: var(--bg);
    border-left: 1px solid var(--line);
    z-index: 24;
  }

  /* Top header for the Me pane, laid out as the left top bar and at its
     height, so that the two read as one: the day and time the schedule is
     at (#me-pane-dt), the "My Schedule" title in the middle, the sync
     code's Paste and Copy at the right. A fixed-height flow child at the top of the pane (the resizer is
     absolutely positioned and the tab bar is pinned to the bottom, so this
     is the first thing in the flex flow). */
  #me-pane-header {
    flex: 0 0 auto;
    height: calc(var(--top-h) - var(--tuck) + var(--safe-top));
    padding-top: var(--safe-top);
    /* As the left top bar: a shorter box with one full-height row, so the
       title and the buttons keep their place and the schedule starts under
       them; equal side tracks, so the title is in the pane's middle. */
    display: grid; grid-template-columns: 1fr auto 1fr;
    grid-template-rows: calc(var(--top-h) - 2 * var(--g-top-lift));
    align-items: center;
    position: relative; z-index: 7;
    background: rgb(246,246,244);
  }
  #me-pane-header .me-pane-title {
    grid-column: 2; grid-row: 1;
    padding: 0 8px; text-align: center;
    font-size: calc(16px * var(--fs)); font-weight: 600; letter-spacing: .01em;
  }
  #me-pane-header .me-pane-extra {
    grid-column: 3; grid-row: 1; justify-self: end;
    display: flex; align-items: center; gap: 4px;
    padding-right: 8px;
  }

  /* The Me pane's own sticky scroll indicator — "what time am I looking
     at", mirroring the left column's #scroll-indicator. It's a flow child
     between the header and the scrolling content, so it stays pinned
     while #me-content scrolls beneath it. Hidden until there are headers
     to track (body.has-me-indicator, set by updateScrollIndicator). */
  #me-scroll-indicator {
    flex: 0 0 auto;
    height: var(--ind-h);
    display: none;
    align-items: center; justify-content: flex-start;
    padding: 0 16px;
    background: var(--surface-2);
    border-bottom: 1px solid var(--line);
    font-size: calc(13px * var(--fs)); font-weight: 600;
    color: var(--text);
    -webkit-user-select: none; user-select: none;
  }
  #me-scroll-indicator .sep { color: var(--muted); margin: 0 8px; }
  body.has-me-indicator #me-scroll-indicator { display: flex; }

  /* Draggable divider on the pane's left edge. Sits just outside the
     pane content; pointer events resize --me-w live (see initMeResize). */
  #me-resizer {
    position: absolute;
    top: 0; bottom: 0; left: calc(var(--me-grip) / -2);
    width: var(--me-grip);
    cursor: col-resize;
    z-index: 27;
    touch-action: none;
  }
  #me-resizer::before {
    content: "";
    position: absolute; top: 0; bottom: 0; left: 50%;
    width: 1px; transform: translateX(-.5px);
    background: var(--line);
  }
  #me-resizer:hover::before,
  body.me-resizing #me-resizer::before {
    background: var(--accent-faint);
    width: 2px;
  }
  body.me-resizing { cursor: col-resize; -webkit-user-select: none; user-select: none; }

  /* The Me pane scrolls independently of the left column. position
     relative so the connector SVG (#me-connectors, position:absolute,
     inset:0) anchors to it exactly as it does inside #content. The header
     above provides the top chrome (incl. safe-area), so only a small
     top pad here; the bottom padding clears the shared controls bar AND
     the tab-bar band so the last item isn't hidden behind them. */
  #me-content {
    position: relative;
    flex: 1 1 auto;
    overflow-y: auto;
    /* It starts where the left lists do: at the height of a day row's rule
       (--day-rule), with no padding above the first bubble. */
    margin-top: var(--day-rule, calc(2.5px + 8.75px * var(--fs)));
    padding: 0 12px calc(var(--bot-h) + var(--tab-h) + var(--safe-bottom) + 16px);
  }

  /* The Me pane's own bottom tab bar — one permanently-active Me button,
     styled and sized identically to #tabbar so the two read as a single
     continuous bar. */
  #me-tabbar {
    position: absolute;
    left: 0; right: 0; bottom: 0;
    height: calc(var(--tab-h) + var(--safe-bottom));
    padding-bottom: var(--safe-bottom);
    background: var(--surface);
    border-top: 1px solid var(--line);
    display: grid; grid-template-columns: 1fr;
    z-index: 25;
  }
}
@media (prefers-color-scheme: dark) and __WIDE_QUERY__ {
  #me-pane-header { background: rgb(17,17,17); }
}
/* On narrow screens neither the Me pane nor its resizer/tab bar
   participate in layout — Me is a normal bottom tab there. */
@media __NARROW_QUERY__ {
  #me-pane { display: none !important; }
}

/* === Legacy empty-session HATCHING mode (build flag SESSIONS_EMPTY_HATCHING) ==
   Active only when <body data-empty-style="hatch"> is emitted. It restores the
   pre-leaf-dot look:
     - the Sessions list drops the per-session disclosure chevron AND the
       talk-less leaf-dot (both are the session bubble's ::before), and reclaims
       most of their gutter;
     - talk-less (event/break) sessions get a faint diagonal hatch over their
       colour instead (the original style: 6%-grey bands, theme-neutral).
   The per-time-header expand/collapse chevron (next to the time labels) is KEPT
   — it stays the affordance for opening collapsed sessions. The bubble gutter
   still toggles inline expand/collapse on tap. */
body[data-empty-style="hatch"][data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"]::before {
  content: none;
}
body[data-empty-style="hatch"][data-active-tab="sessions"][data-active-view="list"] #content .bubble[data-kind="session"] {
  --chev-gap: 11px;
}
body[data-empty-style="hatch"] .bubble.empty-session[data-kind="session"] {
  background-image: repeating-linear-gradient(
    -45deg,
    rgba(128, 128, 128, 0)    0,   rgba(128, 128, 128, 0)    5px,
    rgba(128, 128, 128, .06)  5px, rgba(128, 128, 128, .06)  10px);
}
</style>
</head>
<body__BODY_DATA__>

<header id="topbar">
  <button id="back-btn" hidden>‹&nbsp;Back</button>
  <div id="topbar-left"></div>
  <div id="topbar-dt" class="bar-dt"><span class="tb-date"></span><span class="tb-time"><button class="tb-toggle" type="button" hidden></button><span class="tb-time-text"></span></span></div>
  <h1 id="page-title">Sessions</h1>
  <div id="topbar-pick"></div>
  <span id="now-clock" hidden></span>
  <div id="topbar-extra"></div>
</header>
<div id="scroll-indicator" aria-hidden="true"></div>

<main id="content"></main>

<footer id="bottom-controls">
  <span id="show-me-label">Filter:</span>
  <button id="show-past" class="bar-btn" type="button" aria-pressed="false">Past</button>
  <button id="date-range-toggle" class="bar-btn" type="button" aria-pressed="false">Days</button>
  <button id="types-toggle" class="bar-btn" type="button" aria-pressed="false">Types</button>
</footer>

<div id="types-panel"></div>

<nav id="tabbar">
  <button class="tab-btn" data-tab="sessions"><span class="glyph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 4.5h17M3.5 9.5h17" stroke-width="2.4"/><path d="M9 14.5h11.5M9 19.5h11.5"/></svg></span><span>Sessions</span></button>
  <button class="tab-btn" data-tab="talks"><span class="glyph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 4.5h17M3.5 9.5h17M3.5 14.5h17M3.5 19.5h17"/></svg></span><span>Talks</span></button>
  <button class="tab-btn" data-tab="search"><span class="glyph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/></svg></span><span>Find</span></button>
  <button class="tab-btn" data-tab="me"><span class="glyph"><svg viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12.00 3.40 14.29 9.54 20.84 9.83 15.71 13.91 17.47 20.22 12.00 16.60 6.53 20.22 8.29 13.91 3.16 9.83 9.71 9.54"/></svg></span><span>Me</span></button>
</nav>

<!-- Permanently-affixed right-hand pane, only visible on wide screens
     (see the wide-layout media query / WIDE_QUERY). On narrow screens it is
     display:none and Me remains a normal bottom tab. -->
<aside id="me-pane" aria-label="My Schedule">
  <div id="me-resizer" role="separator" aria-orientation="vertical"
       aria-label="Resize My Schedule pane" title="Drag to resize"></div>
  <div id="me-pane-header">
    <div id="me-pane-dt" class="bar-dt"><span class="tb-date"></span><span class="tb-time"><button class="tb-toggle" type="button" hidden></button><span class="tb-time-text"></span></span></div>
    <span class="me-pane-title">My Schedule</span>
    <span class="me-pane-extra" id="me-pane-extra"></span>
  </div>
  <div id="me-scroll-indicator" aria-hidden="true"></div>
  <div id="me-content"></div>
  <nav id="me-tabbar">
    <button class="tab-btn active" data-tab="me"><span class="glyph"><svg viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12.00 3.40 14.29 9.54 20.84 9.83 15.71 13.91 17.47 20.22 12.00 16.60 6.53 20.22 8.29 13.91 3.16 9.83 9.71 9.54"/></svg></span><span>Me</span></button>
  </nav>
</aside>

<div id="start-note" class="start-note">
  <h1>The Fine Conference App</h1>
  <p class="sn-conf">__CONFERENCE_NAME__</p>
  <p>This was opened in a viewer that doesn&rsquo;t run JavaScript, usually a file preview inside another app. To use it, open the file in a full web browser, such as Chrome, Safari, or Firefox.</p>
  <p>In a mobile browser, it may be easier to load the conference from the file opener page:</p>
  <p class="sn-link"><a href="https://burghoff.github.io/fine_conference_app/" target="_blank" rel="noopener">burghoff.github.io/fine_conference_app</a></p>
</div>

<script>
/*! The Fine Conference App  —  https://github.com/burghoff/fine_conference_app
 *
 * MIT License
 *
 * Copyright (c) 2026 David Burghoff <burghoff@utexas.edu>
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
__DECODER_BLOCK__const DATA = __DATA_INIT__;

/* The program's times are wall-clock times at the conference: "14:40" means
   14:40 where the conference is held, and that is what the app shows on every
   device, wherever it is. They are parsed as if they were this device's own
   local times, which keeps every label and every comparison between two items
   right. What that alone gets wrong is "now", on a device whose clock is set
   to another time zone (a laptop still on home time, someone looking in from
   elsewhere): its 14:40 is not the conference's 14:40.

   So when the data names the conference's time zone (DATA.timezone, an IANA
   name such as "Europe/Zurich"), the current time is first turned into the
   conference's wall clock: confClockMs gives the instant at which THIS
   device's clock reads what the conference's clock reads at `ms`. With no
   time zone in the data, or one this browser does not know, the device's own
   clock is used unchanged, as before. */
const CONF_TZ = (() => {
  const zone = String(DATA.timezone || "").trim();
  if (!zone) return null;
  try {
    return {
      zone,
      fmt: new Intl.DateTimeFormat("en-US", {
        timeZone: zone, hourCycle: "h23",
        year: "numeric", month: "numeric", day: "numeric",
        hour: "numeric", minute: "numeric", second: "numeric",
      }),
    };
  } catch (e) {
    return null;
  }
})();
let _confShift = { slot: null, by: 0 };   // the last shift worked out, per minute
function confClockMs(ms) {
  if (!CONF_TZ) return ms;
  const slot = Math.floor(ms / 60000);
  if (_confShift.slot !== slot) {
    const f = {};
    for (const part of CONF_TZ.fmt.formatToParts(new Date(slot * 60000))) {
      f[part.type] = +part.value;
    }
    const wall = new Date(f.year, f.month - 1, f.day,
                          f.hour % 24, f.minute, f.second).getTime();
    _confShift = { slot, by: isNaN(wall) ? 0 : wall - slot * 60000 };
  }
  return ms + _confShift.by;
}
/* The conference's time zone as a short name ("PST", "GMT+2") at the instant
   `ms`, or "" without one. */
function confZoneName(ms) {
  if (!CONF_TZ) return "";
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: CONF_TZ.zone, timeZoneName: "short",
    }).formatToParts(new Date(ms));
    return (parts.find(x => x.type === "timeZoneName") || {}).value || "";
  } catch (e) {
    return "";
  }
}

/* A timestamp that carries its own offset ("...T09:00:00-05:00", "...Z") names
   an instant, not a wall-clock time. With the conference's zone known, it is
   rewritten here as the wall-clock time at the conference, like the rest. */
if (CONF_TZ) {
  const p2 = n => String(n).padStart(2, "0");
  const toWall = ts => {
    if (typeof ts !== "string" || !/T.*(Z|[+-]\d\d:?\d\d)$/i.test(ts)) return ts;
    const ms = new Date(ts).getTime();
    if (isNaN(ms)) return ts;
    const d = new Date(confClockMs(ms));
    return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}`
         + `T${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
  };
  for (const x of [...(DATA.sessions || []), ...(DATA.talks || [])]) {
    if (x.start_ts) x.start_ts = toWall(x.start_ts);
    if (x.end_ts) x.end_ts = toWall(x.end_ts);
  }
}


/* =============================================================== */
/* state                                                            */
/* =============================================================== */

// Saved state is keyed per conference, by a slug of the conference's own name
// ("SPIE Photonics West 2027" -> "spiephotonicswest2027"). Every app built from
// this template used to share one key, so two conferences opened from the same
// origin (all file:// pages count as one origin in Chrome; so do two pages on
// one host) read each other's schedule and notes — and since ids were then
// S001/T001 in every conference, the stars silently landed on the wrong talks.
const CONFERENCE_SLUG =
  String(DATA.conference_name || "").toLowerCase().replace(/[^a-z0-9]+/g, "") || "conference";
const STORAGE_KEY = "conference.state.v1." + CONFERENCE_SLUG;

// Text-size multiplier bounds and slider step. The Text size slider in the
// Me page's Settings section sets state.fontScale within these bounds;
// applyFontScale turns the value into the --fs CSS variable. Kept here (above
// loadState) because the load-time validator clamps to this range at startup.
const FS_MIN = 0.5;
const FS_MAX = 2.0;
const FS_STEP = 0.1;

// Reserved key in state.notes for the page-level "general conference notes"
// (not tied to any session or talk). It uses characters that can't appear in a
// real session/talk id, so it never collides with item notes and is ignored by
// the session-id-stripping migration.
const CONFERENCE_NOTES_KEY = "__conference__";

/* Latest end time across every session and talk (ms epoch), or null if the
   data carries no end timestamps. Computed once at load — the program is
   fixed, so this never changes during a session. */
const CONFERENCE_END_MS = (() => {
  let max = null;
  for (const x of [...DATA.sessions, ...DATA.talks]) {
    if (!x.end_ts) continue;
    const t = new Date(x.end_ts).getTime();
    if (!isNaN(t) && (max == null || t > max)) max = t;
  }
  return max;
})();

/* True once the last event of the conference has ended. Used to pick a
   sensible default for the "Concluded" filter: after the conference is over,
   a brand-new session (no saved state) has nothing upcoming to show, so we
   default Concluded ON instead of greeting the user with an empty list. A
   returning user's explicitly saved choice always wins — this only seeds the
   default for fresh state. */
function conferenceIsOver() {
  return CONFERENCE_END_MS != null && clockNowMs() > CONFERENCE_END_MS;
}

function defaultState() {
  return {
    schedule: [],
    // Per-id schedule audit log: { id: { op: "add"|"del"|"skip", ts: <ms> } }.
    // Source of truth for sync merges — `schedule` above is just the
    // derived "currently scheduled" subset for fast lookups. On every
    // toggle we update BOTH (toggle writes a new {op, ts} entry); on
    // every import we merge per id (latest ts wins) and rebuild
    // `schedule` from the merged log. Lets us propagate deletions
    // across devices, which the old union-only paste couldn't do.
    // "skip" is a talk taken out of its scheduled session (see isSkipped):
    // not in `schedule`, and not on the schedule through the session either.
    scheduleLog: {},
    // The "Show concluded" toggle is a single global control shared across
    // every tab. When off it hides both past and withdrawn items (neither can
    // still be attended); when on, everything shows. The state key stays
    // `showPast` for backward-compatible persistence/sync. Likewise the Days
    // filter (selectedDates) and Types filter (hiddenTypes) below are global —
    // set them once and they stick as you move between tabs.
    // Default: OFF while the conference is upcoming/running; ON once the whole
    // conference is over (otherwise a fresh visit would show an empty list).
    showPast: conferenceIsOver(),
    activeTab: "sessions",
    tabStacks: {
      sessions: [{ view: "list", scrollY: 0 }],
      talks:    [{ view: "list", scrollY: 0 }],
      search:   [{ view: "list", scrollY: 0 }],
      me:       [{ view: "list", scrollY: 0 }],
    },
    searchQuery: "",
    // Per-session running-delay, in minutes: { sessionId: <int minutes> }.
    // Set from the time line of a Session view's head card to account for
    // a session running behind (or ahead). The delay shifts that session's
    // start/end AND every one of its talks by the same amount — applied to the
    // in-memory item timestamps by applyDelays(), so it flows through
    // every view (lists, schedule, time headers, past/now grouping) uniformly.
    // Persisted locally and carried in the sync payload so the shift travels
    // between devices with the schedule.
    sessionDelays: {},
    // Per-talk delay, in minutes: { talkId: <int minutes> }, set the same way
    // from a Talk view. It moves that talk and every talk of its session that
    // the program starts later, on top of the session's own delay.
    talkDelays: {},
    hiddenTypes: [],          // color tokens to hide globally
    // Sessions and talks the user has hidden from the lists: { id: ±seconds }.
    // A positive value means hidden at that time, a negative one shown again
    // at that time. The time is kept either way so that an import can tell
    // which of two devices acted last (see importState). A hidden session
    // hides its talks with it (see isHidden).
    hidden: {},
    typesPanelOpen: false,
    lastSyncAt: null,         // epoch ms of last successful Paste (import)
    selectedDates: [],        // 'YYYY-MM-DD' filter; [] = show all days
    selectedTimes: {},        // 'YYYY-MM-DD' -> {from, to} clock hours: only that
                              // window of the day; a day absent here is whole
    notes: {},                // {itemId: "free text"} — keyed by session OR talk id
    // Sessions list: ids of sessions currently EXPANDED inline (their talks +
    // full detail shown directly under the bubble, in place of navigating to a
    // separate Session detail view). Local-only UI state — deliberately NOT
    // part of the sync code (see buildSyncPayload), since it's a transient view
    // preference, not schedule data. Multiple may be open at once.
    expandedSessions: [],
    // Me schedule: ids of scheduled sessions the user has opened up to list
    // their talks (see renderMe). Separate from expandedSessions — that one is
    // the Sessions list — and local-only for the same reason.
    meExpandedSessions: [],
    // Width of the wide-screen "Me" pane, in CSS pixels. null = use the
    // default (one third of the viewport). Set by dragging the divider;
    // persisted locally and included in the sync code so the layout
    // preference travels with the schedule. Ignored entirely on narrow
    // screens (the pane is a normal bottom tab there).
    meWidth: null,
    // Global text-size multiplier for readability. 1 = default; set by the
    // Text size slider in the Me page's Settings section. Applied by writing
    // --fs on the root, which every font-size reads via calc(px * var(--fs)),
    // so it scales TEXT ONLY (see applyFontScale). Local-only — deliberately
    // NOT in the sync payload, since comfortable text size is per-device (a
    // phone and a desktop monitor want different sizes), not schedule data.
    fontScale: 1,
    // Local, per-device choice for the export icon in the Me header:
    // "copy" | "share" (Share is only offered where navigator.share exists).
    // Like fontScale, this is a device preference, not schedule data, so it is
    // deliberately NOT in the sync payload — it never travels between devices.
    exportMethod: "copy",
  };
}

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return defaultState();
    const s = { ...defaultState(), ...JSON.parse(raw) };
    // Migration: `showPast` used to be a per-tab object
    // ({sessions, talks, search, me}); it's now a single global boolean.
    // Collapse any legacy object form to true if ANY tab had it on.
    if (s.showPast && typeof s.showPast === "object") {
      s.showPast = Object.values(s.showPast).some(Boolean);
    } else {
      s.showPast = !!s.showPast;
    }
    // Migration: session-level notes were removed — only per-talk notes
    // are kept. Strip any keys that correspond to session ids so they
    // can't surface in older sync codes either.
    if (s.notes && typeof s.notes === "object") {
      const sessionIds = new Set(DATA.sessions.map(x => x.id));
      for (const key of Object.keys(s.notes)) {
        if (sessionIds.has(key)) delete s.notes[key];
      }
    }
    // Migration: legacy `dateRange: {start, end}` filter was replaced
    // by `selectedDates: [...]`. We can't expand a range to a set here
    // because ALL_DATES isn't built yet — but a single-day range (the
    // common case from the old day-chip presets) translates cleanly,
    // so preserve those. Anything else resets to "all days".
    if (!Array.isArray(s.selectedDates)) {
      const dr = s.dateRange;
      if (dr && typeof dr === "object"
          && dr.start && dr.end && dr.start === dr.end) {
        s.selectedDates = [dr.start];
      } else {
        s.selectedDates = [];
      }
    }
    delete s.dateRange;
    s.selectedDates = contiguousDays(s.selectedDates);
    s.selectedTimes = sanitizeSelectedTimes(s.selectedTimes, s.selectedDates);
    // Migration: synthesize `scheduleLog` for users whose state predates
    // it. Every currently-scheduled id gets a baseline "add" entry; any
    // subsequent add or delete (on any device) will outrank this on
    // sync because it'll carry a real timestamp. We use lastSyncAt as
    // the baseline if known so that if the OTHER device added a NEW
    // item AFTER the last sync, that addition still wins.
    if (!s.scheduleLog || typeof s.scheduleLog !== "object") {
      const base = (typeof s.lastSyncAt === "number") ? s.lastSyncAt : 0;
      s.scheduleLog = {};
      for (const id of (Array.isArray(s.schedule) ? s.schedule : [])) {
        s.scheduleLog[id] = { op: "add", ts: base };
      }
    }
    if (!Array.isArray(s.expandedSessions)) s.expandedSessions = [];
    if (!Array.isArray(s.meExpandedSessions)) s.meExpandedSessions = [];
    // Drop any trailing "searchresults:" views from each restored nav stack.
    // Click-searches (tapping an author/affiliation/presider) push a TEMPORARY
    // results view onto the current tab's stack; persisting them means a reload
    // can land on — or Back into — a stale search-results page. Pop the ones
    // sitting at the top so the stack restores to the real content beneath (the
    // root is always kept).
    if (s.tabStacks && typeof s.tabStacks === "object") {
      for (const k of Object.keys(s.tabStacks)) {
        const st = s.tabStacks[k];
        if (!Array.isArray(st)) continue;
        while (st.length > 1) {
          const top = st[st.length - 1];
          if (top && typeof top.view === "string"
              && top.view.startsWith("searchresults:")) st.pop();
          else break;
        }
      }
    }
    // Validate the text-size multiplier: must be a finite number within the
    // supported range; anything else falls back to 1 (default size).
    if (typeof s.fontScale !== "number" || !isFinite(s.fontScale)) {
      s.fontScale = 1;
    } else {
      s.fontScale = Math.max(FS_MIN, Math.min(FS_MAX, s.fontScale));
    }
    // Validate the export-icon preference; anything unknown falls back to Copy.
    if (!["copy", "share"].includes(s.exportMethod)) s.exportMethod = "copy";
    // Validate per-session delays: keep only finite, whole-minute, non-zero
    // entries (a 0 means "no shift", so it's dropped to keep the map lean).
    s.sessionDelays = sanitizeDelays(s.sessionDelays);
    s.talkDelays = sanitizeDelays(s.talkDelays);
    s.hidden = sanitizeHidden(s.hidden);
    return s;
  } catch (_) { return defaultState(); }
}
function saveState() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); }
  catch (_) {}
}

// Whether this is the very first load on this device (nothing persisted yet) —
// captured BEFORE loadState so the single-track auto-expand below can tell a
// brand-new install from a returning one. loadState never writes, so the key is
// still absent here on a genuine first load.
let isFirstLoad = false;
try { isFirstLoad = !localStorage.getItem(STORAGE_KEY); } catch (_) { isFirstLoad = false; }

let state = loadState();

/* indexes */
const sessionMap = Object.fromEntries(DATA.sessions.map(s => [s.id, s]));
const talkMap    = Object.fromEntries(DATA.talks.map(t => [t.id, t]));

// Fold any persisted session and talk delays into the in-memory item
// timestamps so every subsequent read (sorting, time headers, past/now
// grouping, displayed ranges) sees the shifted times. Idempotent — recomputes
// from cached bases.
applyDelays();

// An item's location, falling back to its parent session's location when the
// item is a talk whose own location is UNSPECIFIED. The two empty cases are
// deliberately distinct:
//   * location missing / null  -> unspecified: infer from the session.
//   * location === ""          -> an explicit blank the processor chose to
//                                 assign; honored as "no location", NOT
//                                 inferred from the session.
// Any non-empty session/talk location is returned as-is.
function effectiveLocation(item) {
  if (item.location != null) return item.location;   // "" stays "" (explicit)
  if (item.session_id) {
    const s = sessionMap[item.session_id];
    if (s && s.location) return s.location;
  }
  return "";
}

// The COMPACT location for space-constrained bubbles (lists, schedule, search).
// Prefers the optional `short_location` the processor may supply; otherwise
// falls back to the full effectiveLocation, so conferences that don't provide
// short_location are unaffected. Detail views keep using effectiveLocation (the
// full string).
function effectiveShortLocation(item) {
  if (item.short_location) return item.short_location;       // own compact form
  if (item.location != null) return item.location;          // own full (or explicit "")
  if (item.session_id) {                                    // talk inherits from session
    const s = sessionMap[item.session_id];
    if (s) return s.short_location || s.location || "";
  }
  return "";
}

// Heal state saved before the empty-session guard existed: drop any persisted
// expansion of a session that isn't actually expandable (no resolvable talks,
// or no longer present in the data). Such ids render nothing yet would surface
// a Collapse All control for nothing. Done here — not in loadState — because
// isExpandableSession needs the maps above, which don't exist when loadState
// runs. Save only if something was actually pruned.
if (Array.isArray(state.expandedSessions) && state.expandedSessions.length) {
  const kept = state.expandedSessions.filter(isExpandableSession);
  if (kept.length !== state.expandedSessions.length) {
    state.expandedSessions = kept;
    saveState();
  }
}
// Same for the Me schedule's opened-up sessions: only a session that is still
// in the schedule and has talks can be open there.
if (Array.isArray(state.meExpandedSessions) && state.meExpandedSessions.length) {
  const kept = state.meExpandedSessions.filter(
    id => isExpandableSession(id) && state.schedule.includes(id));
  if (kept.length !== state.meExpandedSessions.length) {
    state.meExpandedSessions = kept;
    saveState();
  }
}

// True when the program has PARALLEL tracks — any two sessions whose times
// overlap, or that start at the same moment. A conference with none of these is
// single-track (one linear sequence of sessions). Two checks so it's robust even
// when sessions carry only a start time:
//   1. duplicate start_ts  -> two sessions begin together = parallel.
//   2. interval overlap     -> sorted by start, any session begins before the
//      previous one ends. (Comparing each session to its immediate predecessor
//      suffices: if a non-adjacent pair overlaps, an adjacent pair does too.)
// Back-to-back sessions (one ends exactly as the next begins) are NOT parallel.
function hasParallelSessions() {
  const starts = new Set();
  for (const s of DATA.sessions) {
    if (s.start_ts == null) continue;
    const k = String(s.start_ts);
    if (starts.has(k)) return true;
    starts.add(k);
  }
  const ivals = DATA.sessions
    .filter(s => s.start_ts != null && s.end_ts != null)
    .map(s => [+s.start_ts, +s.end_ts])
    .filter(([a, b]) => isFinite(a) && isFinite(b))
    .sort((p, q) => p[0] - q[0]);
  for (let i = 1; i < ivals.length; i++) {
    if (ivals[i][0] < ivals[i - 1][1]) return true;
  }
  return false;
}

// First launch only: a SINGLE-TRACK conference (no parallel sessions) opens with
// every session expanded — there are no competing tracks to choose between, so
// the whole linear program reads best fully unfolded. Multi-track conferences
// keep the default collapsed list. This fires only when nothing is persisted yet
// (isFirstLoad), so once the user expands/collapses anything their choice sticks;
// returning visitors always keep their saved expansion state.
if (isFirstLoad && !hasParallelSessions()) {
  state.expandedSessions = DATA.sessions.map(s => s.id).filter(isExpandableSession);
}

const scheduledIds = () => new Set(state.schedule);

/* type color -> human label. */
/* Type-color -> human label, broken out per tab because 'orange' means
   different things in Sessions ("Other": Plenary/Poster/Short Course/
   Postdeadline/etc.) vs Talks ("Plenary & Tutorial"). The base map is
   used for the union (Search) view as a fallback. */
/* Type registries now come FROM THE DATA. The processor bakes a list of
   {id, label} per tab into DATA.session_types / DATA.talk_types, where `id`
   is the color token the app filters and groups on. We derive the label maps
   and the canonical orderings from those lists, falling back to the built-in
   default values if a data file predates the registries. */
const _DEFAULT_SESSION_TYPES = [
  { id: "blue",    label: "Applications & Technology" },
  { id: "violet",  label: "Fundamental Science" },
  { id: "emerald", label: "Science & Innovations" },
  { id: "amber",   label: "Symposia" },
  { id: "orange",  label: "Other Sessions" },
];
const _DEFAULT_TALK_TYPES = [
  { id: "orange", label: "Plenary & Tutorial" },
  { id: "indigo", label: "Invited" },
  { id: "rose",   label: "Postdeadline" },
  { id: "teal",   label: "Poster" },
  { id: "slate",  label: "Short Course" },
  { id: "pink",   label: "Contributed" },
];
const _SESSION_TYPES = (Array.isArray(DATA.session_types) && DATA.session_types.length)
  ? DATA.session_types : _DEFAULT_SESSION_TYPES;
const _TALK_TYPES = (Array.isArray(DATA.talk_types) && DATA.talk_types.length)
  ? DATA.talk_types : _DEFAULT_TALK_TYPES;

/* ── Dynamic category colors ───────────────────────────────────────────
   The processor ships the actual RGB for each color token inside the
   type registries: every {id, label} entry may also carry
   {fg, bg_light, bg_dark}. We synthesize the matching CSS at runtime and
   append it to <head>, AFTER the static :root block above, so:
     • new tokens the static CSS never defined (e.g. "sky") get real
       colors instead of the gray fallback, and
     • any token the processor re-colors overrides the baked-in default.
   Entries without RGB are skipped and keep whatever the static CSS gave
   them (or the gray fallback), so older data files still render fine. */
(function injectTypeColors() {
  const entries = [...(_SESSION_TYPES || []), ...(_TALK_TYPES || [])];
  const seen = new Set();
  const rootLines = [];
  const darkLines = [];
  const classLines = [];
  for (const t of entries) {
    if (!t || !t.id || seen.has(t.id)) continue;
    if (!t.fg && !t.bg_light && !t.bg_dark) continue;   // no RGB → leave as-is
    seen.add(t.id);
    const id = t.id;
    if (t.fg)       rootLines.push(`--c-${id}-fg: ${t.fg};`);
    if (t.bg_light) rootLines.push(`--c-${id}-bg: ${t.bg_light};`);
    if (t.bg_dark)  darkLines.push(`--c-${id}-bg: ${t.bg_dark};`);
    classLines.push(
      `.bubble.clr-${id}{background:var(--c-${id}-bg);border-left-color:var(--c-${id}-fg);}`);
    classLines.push(
      `.detail-head.clr-${id}{background:var(--c-${id}-bg);border-left-color:var(--c-${id}-fg);}`);
  }
  if (!rootLines.length && !darkLines.length && !classLines.length) return;
  const css =
    `:root{${rootLines.join("")}}` +
    (darkLines.length
      ? `@media (prefers-color-scheme: dark){:root{${darkLines.join("")}}}`
      : "") +
    classLines.join("");
  const styleEl = document.createElement("style");
  styleEl.id = "dynamic-type-colors";
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
})();

const TYPE_LABELS_SESSION = Object.fromEntries(_SESSION_TYPES.map(t => [t.id, t.label]));
const TYPE_LABELS_TALK    = Object.fromEntries(_TALK_TYPES.map(t => [t.id, t.label]));
const TYPE_LABELS = {
  ...TYPE_LABELS_SESSION,
  ...TYPE_LABELS_TALK,
};
/* Union-view label for any id that means different things in Sessions vs
   Talks: show both, separated by " / ". */
for (const id in TYPE_LABELS_TALK) {
  if (TYPE_LABELS_SESSION[id] && TYPE_LABELS_SESSION[id] !== TYPE_LABELS_TALK[id]) {
    TYPE_LABELS[id] = TYPE_LABELS_SESSION[id] + " / " + TYPE_LABELS_TALK[id];
  }
}
function labelForType(color, tab) {
  if (tab === "sessions") return TYPE_LABELS_SESSION[color] || color;
  if (tab === "talks")    return TYPE_LABELS_TALK[color]    || color;
  return TYPE_LABELS[color] || color;
}

/* Canonical orderings of types as they appear in the Types panel. */
const SESSION_TYPE_ORDER = _SESSION_TYPES.map(t => t.id);
const TALK_TYPE_ORDER    = _TALK_TYPES.map(t => t.id);

/* Counts of each color, computed once. */
const SESSION_TYPE_COUNTS = (() => {
  const c = {}; for (const x of DATA.sessions) { const k = x.color || "neutral"; c[k] = (c[k]||0)+1; } return c;
})();
const TALK_TYPE_COUNTS = (() => {
  const c = {}; for (const x of DATA.talks) { const k = x.color || "neutral"; c[k] = (c[k]||0)+1; } return c;
})();
function typesForTab(tab) {
  if (tab === "sessions") {
    return SESSION_TYPE_ORDER
      .filter(c => SESSION_TYPE_COUNTS[c] > 0)
      .map(c => ({ color: c, count: SESSION_TYPE_COUNTS[c] }));
  }
  if (tab === "talks") {
    return TALK_TYPE_ORDER
      .filter(c => TALK_TYPE_COUNTS[c] > 0)
      .map(c => ({ color: c, count: TALK_TYPE_COUNTS[c] }));
  }
  // Search / Me: union, with sessions order first.
  const merged = {};
  for (const k in SESSION_TYPE_COUNTS) merged[k] = (merged[k]||0) + SESSION_TYPE_COUNTS[k];
  for (const k in TALK_TYPE_COUNTS)    merged[k] = (merged[k]||0) + TALK_TYPE_COUNTS[k];
  const order = [...SESSION_TYPE_ORDER, ...TALK_TYPE_ORDER.filter(c => !SESSION_TYPE_ORDER.includes(c))];
  return order.filter(c => merged[c] > 0).map(c => ({ color: c, count: merged[c] }));
}

function isTypeHidden(color) {
  return state.hiddenTypes.includes(color || "neutral");
}

/* ---- hidden items -------------------------------------------------------
   The user can hide a talk or a session by holding its + (in a list or
   in its detail), which opens a small menu (see openAddMenu). Hidden
   items leave the Sessions, Talks and Find lists. They are listed on a page
   of their own, reached from the eye button on the Me page. The Me schedule
   and a session's own
   agenda are not browsing lists and show their items regardless, dimmed.
   The conference's data can also start an item off hidden ("hidden": true
   on a session or a talk): it is hidden until the user shows it again, and
   what the user chose always wins over that.
   See defaultState for state.hidden. */
function sanitizeHidden(raw) {
  const out = {};
  if (raw && typeof raw === "object") {
    for (const id in raw) {
      const n = Math.round(Number(raw[id]));
      if (isFinite(n) && n !== 0) out[id] = n;
    }
  }
  return out;
}
function hiddenByDefault(id) {
  const it = sessionMap[id] || talkMap[id];
  return !!(it && it.hidden);
}
function isHiddenId(id) {
  const v = (state.hidden || {})[id] || 0;
  return v ? v > 0 : hiddenByDefault(id);
}
/* Hidden itself, or a talk of a hidden session. */
function isHidden(it) {
  return isHiddenId(it.id) || (!!it.session_id && isHiddenId(it.session_id));
}
function setHidden(id, on) {
  if (!state.hidden) state.hidden = {};
  // Later than whatever is recorded, so this action wins a merge.
  const at = Math.max(Math.floor(Date.now() / 1000),
                      Math.abs(state.hidden[id] || 0) + 1);
  state.hidden[id] = on ? at : -at;
  saveState();
}
/* The ids hidden as such (not the talks that are hidden with their session). */
function hiddenIds() {
  const ids = new Set(Object.keys(state.hidden || {}));
  for (const it of DATA.sessions) if (it.hidden) ids.add(it.id);
  for (const it of DATA.talks) if (it.hidden) ids.add(it.id);
  return [...ids].filter(id => (sessionMap[id] || talkMap[id]) && isHiddenId(id));
}
const EYE_OFF_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 12s3.5-6.5 9.5-6.5 9.500 6.500 9.500 6.500-3.500 6.500-9.500 6.500S2.500 12 2.500 12z"/><circle cx="12" cy="12" r="2.800"/><path d="M4.500 3.500l15 17"/></svg>';

const EYE_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 12s3.5-6.5 9.5-6.5 9.500 6.500 9.500 6.500-3.500 6.500-9.500 6.500S2.500 12 2.500 12z"/><circle cx="12" cy="12" r="2.800"/></svg>';
const CLOCK_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.2 2"/></svg>';
const PIN_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21.5s-6.5-5.9-6.5-11.3a6.5 6.5 0 0 1 13 0c0 5.4-6.5 11.3-6.5 11.3z"/><circle cx="12" cy="10.2" r="2.4"/></svg>';
const HANDLE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>';
const PLUS_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M5 12h14M12 5v14"/></svg>';
const SWAP_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 8h14l-3.5-3.5M19 16H5l3.5 3.5"/></svg>';
const MINUS_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M5 12h14"/></svg>';

const X_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
const DOTS_SVG = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="12" cy="19" r="1.9"/></svg>';

/* How `item` is hidden: on its own, with its session, or not at all. */
function hiddenHow(item) {
  const own = isHiddenId(item.id);
  const viaSession = !!item.session_id && !own && isHiddenId(item.session_id);
  return { own, viaSession, noun: item.session_id ? "talk" : "session" };
}
/* Hide `item`, or show it again; a talk hidden with its session is shown
   again from the session, so for it this only says so. */
function toggleHidden(item) {
  const { own, viaSession } = hiddenHow(item);
  if (viaSession) {
    flashToast("Hidden with its session. Unhide the session to show it.");
    return;
  }
  setHidden(item.id, !own);
  flashToast(own ? "No longer hidden."
                 : "Hidden (can be unhidden from Me)",
             own ? null : () => unhideAgain([item.id]));
  rerenderPreservingAnchor();
}
/* Take a hide back: show `ids` again (the Undo under its message). */
function unhideAgain(ids) {
  for (const id of ids) if (isHiddenId(id)) setHidden(id, false);
  rerenderPreservingAnchor();
}

/* The line in a hidden item's header card that says it is hidden, or null
   for an item that is not. A label only; a tap on it does nothing of its own. */
function hiddenTag(item) {
  const { own, viaSession } = hiddenHow(item);
  if (!own && !viaSession) return null;
  return el("div", { class: "dh-hidden" },
    [el("span", { html: EYE_OFF_SVG, style: "display:inline-flex" }),
      viaSession ? "Hidden with its session" : "Hidden"]);
}

/* The menu a hold on a + opens, beside that + (`btn`): add to or remove from
   the schedule, as a tap on the + does; show the item's room on the venue map
   (only when the map has that room); and hide the item or show it again.
   One menu at a time.

   Back with the menu open closes the menu and goes nowhere (see the popstate
   handler). Opening one of the items the menu lists leaves a note on the view
   being left (`_menuNote`, kept in that view's history entry), so that coming
   Back to it finds the menu open again. */
let _addMenu = null;
let _addMenuAt = 0;         // when it was opened
let _addMenuFor = null;     // the id of the item it is the menu of, if of one
let _menuNote = null;        // { id, detail }: the menu open as its view is left
let _menuBackUndo = 0;       // when a Back that only closed the menu was undone
function closeAddMenu() {
  if (_addMenu) { _addMenu.remove(); _addMenu = null; }
  _addMenuFor = null;
}
/* Open the menu of the item a note names again, on the + that is on screen:
   the list is drawn and scrolled back to its place over a frame or two, so
   this looks again until the + is there. */
function reopenAddMenu(note, tries) {
  tries = tries || 0;
  const item = note && (talkMap[note.id] || sessionMap[note.id]);
  if (!item || _addMenu) return;
  const again = () => {
    if (tries < 20) requestAnimationFrame(() => reopenAddMenu(note, tries + 1));
  };
  if (tries < 2) { again(); return; }
  const id = CSS.escape(note.id);
  const sel = note.detail ? `.detail-head[data-detail-id="${id}"] .dh-add`
                          : `.bubble[data-bubble-id="${id}"] > .schedule-btn`;
  const btn = [...document.querySelectorAll(sel)].find(b => {
    const r = b.getBoundingClientRect();
    return r.width && r.bottom > 0 && r.top < window.innerHeight;
  });
  if (btn) openAddMenu(btn, item); else again();
}
function openAddMenu(btn, item, at) {
  closeAddMenu();
  _addMenuFor = item.id;
  const isTalk = !!item.session_id;
  const added = state.schedule.includes(item.id) || (isTalk && isImplicit(item.id));
  const { own, viaSession, noun } = hiddenHow(item);
  _addMenuAt = Date.now();
  const line = (svg, text, fn, off) => el("button", {
    type: "button",
    class: off ? "off" : "",
    // A line of its own menu is the end of this item's part in a selection.
    onclick: (e) => { e.stopPropagation(); closeAddMenu(); pickDrop(item.id); fn(); },
  }, [el("span", { html: svg, style: "display:inline-flex" }), text]);
  const loc = effectiveLocation(item);
  // What adding the item would collide with: the menu also offers to add it
  // in their place, and lists them under that line, each a small bubble that
  // opens the item as its bubble in a list does.
  const clashes = added ? [] : conflictsOfAdding(item);
  const swap = clashes.length ? [
    el("button", {
      type: "button", class: "swap",
      onclick: (e) => {
        e.stopPropagation(); closeAddMenu(); pickDrop(item.id);
        addInPlaceOf(item, clashes);
      },
    }, [el("span", { html: SWAP_SVG, style: "display:inline-flex" }), "Add in place of:"]),
    ...clashes.map(c => {
      // The speaker line of its bubble, without a search's highlights.
      const by = c.session_id ? legacyTalkByline(c, 0) : presiderByline(c, null, false);
      const clr = c.color || "neutral";
      return el("button", {
        type: "button", class: "swap-item",
        style: `background: var(--c-${clr}-bg); border-left-color: var(--c-${clr}-fg)`,
        onclick: (e) => {
          e.stopPropagation(); closeAddMenu();
          _menuNote = { id: item.id, detail: !!btn.closest(".detail-head") };
          navigate(c.session_id ? `talk:${c.id}` : `session:${c.id}`);
        },
      }, [
        el("span", { class: "swap-title", html: titleHtml(displayTitle(c) || "(untitled)") }),
        by && by.trim() && by !== "&nbsp;" ? el("span", { class: "swap-sub", html: by }) : null,
      ]);
    }),
  ] : [];
  const menu = el("div", { class: "add-menu", role: "menu" }, [
    line(added ? MINUS_SVG : PLUS_SVG,
         added ? "Remove from schedule" : "Add to schedule",
         () => toggleOnSchedule(item.id)),
    ...swap,
    loc && MAP_LOC[loc] ? line(PIN_SVG, "Locate", () => openMap(loc)) : null,
    line(own ? EYE_SVG : EYE_OFF_SVG,
         viaSession ? "Hidden with its session"
                    : own ? `Unhide this ${noun}` : `Hide this ${noun}`,
         () => toggleHidden(item), viaSession),
  ]);
  _addMenu = el("div", {
    class: "add-menu-backdrop",
    // It takes no presses of its own (see .add-menu-backdrop); the menu's
    // come up through it.
    oncontextmenu: (e) => e.preventDefault(),
  }, menu);
  document.body.appendChild(_addMenu);
  // Under the +, its right edge on the +'s; above it where there is no room.
  // A mouse that pressed elsewhere on the bubble (`at`) gets it at the
  // pointer, as a right-click menu is: on a wide page the + can be far away.
  const r = btn.getBoundingClientRect(), m = menu.getBoundingClientRect();
  let left = Math.max(8, Math.min(r.right, window.innerWidth - 8) - m.width);
  let top = r.bottom + 6;
  if (top + m.height > window.innerHeight - 8) top = Math.max(8, r.top - 6 - m.height);
  if (at) {
    left = Math.max(8, Math.min(at.x, window.innerWidth - 8 - m.width));
    top = at.y + 2;
    if (top + m.height > window.innerHeight - 8) top = Math.max(8, at.y - 2 - m.height);
  }
  menu.style.left = left + "px";
  menu.style.top = top + "px";
}

/* How long a press on a bubble may last and still be a tap (see makeBubble). */
const BUBBLE_HOLD_MS = 500;

/* A hold anywhere on a bubble, or on the head card of a talk's or session's
   page, opens the menu of its +; so does a right-click. A quick tap is left
   alone. The click that the release of a hold produces is swallowed, so it
   does not also add, remove, open or go anywhere. */
const ADD_HOLD_MS = 500, ADD_HOLD_TOL = 10;
let _addHold = null;         // { timer, x, y, btn, item } while a press is down
let _addHoldSwallow = null;  // the element whose next click is the hold's release
let _addSwallowTimer = 0;    // forgets that, and _menuTap, once the release is past
let _menuTap = null;         // { list, own, done }: the press that put a menu away
let _noPressTimer = 0;       // ends body.no-press a while after its press
let _addPointer = "";        // the kind of pointer last pressed: "mouse", "touch", "pen"
let _pick = null;            // { tab, view } while items are selected by a hold (pickStart)
let _pickDrawn = "";         // the number the top bar shows selected; "" when it shows none
function addTargetAt(e) {
  let btn = e.target.closest(".schedule-btn, .dh-add");
  let host = btn, onBtn = !!btn;
  if (!btn) {
    const b = e.target.closest(".bubble[data-bubble-id], .detail-head[data-detail-id]");
    const head = !!b && b.classList.contains("detail-head");
    const sb = b && b.querySelector(head ? ".dh-add" : ":scope > .schedule-btn");
    if (!sb) return null;
    // The zone around a bubble's circle counts as the circle (see inAddZone).
    const br = sb.getBoundingClientRect(), wr = b.getBoundingClientRect();
    const pad = Math.max(0, wr.right - br.right);
    onBtn = !head && !!br.width
      && e.clientX >= br.left - pad && e.clientX <= br.right + pad
      && e.clientY >= br.top - pad && e.clientY <= br.bottom + pad;
    btn = sb; host = b;
  }
  const holder = btn.closest(".bubble[data-bubble-id], .detail-head[data-detail-id]");
  const id = holder && (holder.dataset.bubbleId || holder.dataset.detailId);
  const item = id && (talkMap[id] || sessionMap[id]);
  if (!item) return null;
  // Where a mouse's menu opens when it pressed off the circle (see openAddMenu).
  const at = !onBtn && _addPointer === "mouse" ? { x: e.clientX, y: e.clientY } : null;
  return { btn, host, item, at };
}
function endAddHold() {
  if (_addHold) { clearTimeout(_addHold.timer); _addHold = null; }
  // The release's click, if any, comes straight after this event.
  if (_addHoldSwallow || _menuTap) {
    clearTimeout(_addSwallowTimer);
    _addSwallowTimer = setTimeout(() => { _addHoldSwallow = null; _menuTap = null; }, 400);
  }
  // A touch browser shows a tap as pressed for a moment after it has ended.
  if (document.body.classList.contains("no-press")) {
    clearTimeout(_noPressTimer);
    _noPressTimer = setTimeout(() => document.body.classList.remove("no-press"), 500);
  }
}
document.addEventListener("pointerdown", (e) => {
  _addPointer = e.pointerType || "";
  // A new press: the last one's release is over, whether a click came of
  // it or not (none does of a touch hold), so nothing of it is dropped now.
  clearTimeout(_addSwallowTimer);
  _addHoldSwallow = null; _menuTap = null;
  if (e.button > 0 || e.ctrlKey || e.metaKey) return;
  const t = addTargetAt(e);
  if (!t) return;
  if (_addHold) clearTimeout(_addHold.timer);
  _addHold = {
    x: e.clientX, y: e.clientY, btn: t.btn, host: t.host,
    timer: setTimeout(() => {
      _addHold = null;
      if (!t.btn.isConnected) return;   // the list was redrawn under the press
      _addHoldSwallow = t.host;
      openAddMenu(t.btn, t.item, t.at);
      pickHeld(t);
    }, ADD_HOLD_MS),
  };
}, true);
document.addEventListener("pointermove", (e) => {
  if (_addHold && (Math.abs(e.clientX - _addHold.x) > ADD_HOLD_TOL
                   || Math.abs(e.clientY - _addHold.y) > ADD_HOLD_TOL)) {
    clearTimeout(_addHold.timer); _addHold = null;
  }
}, true);
document.addEventListener("pointerup", endAddHold, true);
document.addEventListener("pointercancel", endAddHold, true);
document.addEventListener("click", (e) => {
  // The tap that put a menu away (see the pointerdown handler after
  // openItemMenuByKey) does nothing on the list, wherever it landed: not
  // on a +, not on the arrow that opens a session. On the bubble the menu
  // belonged to, it lets that bubble go.
  const tap = _menuTap;
  if (tap && tap.list.contains(e.target)) {
    e.stopPropagation(); e.preventDefault();
    _addHoldSwallow = null;
    if (tap.own && !tap.done) {
      tap.done = true;
      const b = e.target.closest && e.target.closest(".bubble[data-bubble-id]");
      if (b && b.dataset.bubbleId === tap.own) pickToggle(tap.own);
    }
    return;
  }
  if (!_addHoldSwallow) return;
  const mine = _addHoldSwallow.contains(e.target);
  _addHoldSwallow = null;
  if (mine) { e.stopPropagation(); e.preventDefault(); }
}, true);
document.addEventListener("contextmenu", (e) => {
  const t = addTargetAt(e);
  if (!t) return;
  e.preventDefault();                 // a right-click, or a touch hold's callout
  if (_addMenu) return;               // the hold has already opened it
  if (_addHold) {                     // a touch hold the browser reported first
    clearTimeout(_addHold.timer); _addHold = null;
    _addHoldSwallow = t.host;
  }
  openAddMenu(t.btn, t.item, t.at);
  pickHeld(t);
}, true);
// The menu's keys. Down and Up move along its lines, and Enter or Space does
// the line they are on (a menu the 0 key opened starts on its first line; see
// openItemMenuByKey). 0 puts the menu away again, as Escape does. Any other
// key closes the menu and is then acted on as usual. The keys the menu takes
// are kept from the page's own shortcuts, which would also move the
// selection, open the item or go back.
function setAddMenuLine(line) {
  if (!_addMenu || !line) return;
  for (const b of _addMenu.querySelectorAll(".add-menu button.cur")) b.classList.remove("cur");
  line.classList.add("cur");
  line.scrollIntoView({ block: "nearest" });
}
document.addEventListener("keydown", (e) => {
  if (!_addMenu) return;
  const take = () => { e.preventDefault(); e.stopImmediatePropagation(); };
  if (!e.ctrlKey && !e.metaKey && !e.altKey) {
    const lines = [..._addMenu.querySelectorAll(".add-menu button")];
    const at = lines.findIndex(b => b.classList.contains("cur"));
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      take();
      const down = e.key === "ArrowDown";
      const to = at < 0 ? (down ? 0 : lines.length - 1)
                        : Math.max(0, Math.min(lines.length - 1, at + (down ? 1 : -1)));
      setAddMenuLine(lines[to]);
      return;
    }
    if (at >= 0 && (e.key === "Enter" || e.key === " " || e.key === "Spacebar")) {
      take();
      if (!e.repeat) lines[at].click();
      return;
    }
    if (e.key === "0") {
      take();
      if (!e.repeat) closeAddMenu();
      return;
    }
  }
  closeAddMenu();
  if (e.key === "Escape") take();
}, true);
/* The 0 key: open the menu of the item the keyboard is on, as a right-click
   on it does, with its first line ready for Enter. On a talk's or session's
   page with nothing selected, it is the menu of the page's own item. Says
   whether a menu was opened. */
function openItemMenuByKey() {
  let host = typeof cursorItemEl === "function" ? cursorItemEl() : null;
  if (host && !isSchedulable(host)) host = null;
  const picked = !!host;
  if (!host) host = document.querySelector("#content .detail-head[data-detail-id]");
  if (!host) return false;
  const head = host.classList.contains("detail-head");
  const btn = host.querySelector(head ? ".dh-add" : ":scope > .schedule-btn");
  const id = host.dataset.bubbleId || host.dataset.detailId;
  const item = id && (talkMap[id] || sessionMap[id]);
  if (!btn || !item) return false;
  btn.scrollIntoView({ block: "nearest" });
  // Show which item the menu is for.
  if (picked && !_selActive) { _selActive = true; applySelection(); }
  openAddMenu(btn, item);
  setAddMenuLine(_addMenu.querySelector(".add-menu button"));
  return true;
}
window.addEventListener("resize", closeAddMenu);
// A press outside an open menu puts the menu away, and so does scrolling.
// The press goes on to what it landed on: a button of the bars does its
// work, and a drag scrolls the list. While items are being selected (see
// pickStart) a tap on the list goes on too: on another bubble it selects
// that one or lets it go, as it would without the menu, so that selecting
// more takes one tap each. The bubble the menu belongs to it lets go,
// wherever on it the tap lands. With nothing being selected (a menu of a
// page's own +, or of the wide Me pane) a tap on the list would open what
// is under it, so there it does no more than put the menu away. Those two
// are done by the click handler above, from what is noted here.
document.addEventListener("pointerdown", (e) => {
  const t = e.target;
  if (!_addMenu || !t || !t.closest || t.closest(".add-menu")) return;
  const of = _addMenuFor;
  closeAddMenu();
  const list = t.closest("#content, #me-content");
  if (!list) return;
  const picking = list.id === "content" && pickAlive();
  const b = t.closest(".bubble[data-bubble-id]");
  const own = picking && !!b && !!of && b.dataset.bubbleId === of
    && pickIds().includes(of);
  if (picking && !own) return;
  _menuTap = { list, own: own ? of : null, done: false };
  if (own) return;
  // Nor does what is under it look pressed.
  clearTimeout(_noPressTimer);
  document.body.classList.add("no-press");
}, true);
document.addEventListener("scroll", (e) => {
  if (!_addMenu) return;
  const t = e.target;
  if (t && t.nodeType === 1 && t.closest(".add-menu")) return;
  // Not the scrolling that brought the menu's own + into view as it opened.
  if (Date.now() - _addMenuAt < 300) return;
  closeAddMenu();
}, true);
// A press on a bubble or a + is never the start of a text selection, whatever
// the browser's own long press finds under the finger: not while it is held,
// not while its menu is open, and not on the release that follows.
document.addEventListener("selectstart", (e) => {
  if (_addHold || _addMenu || _addHoldSwallow) e.preventDefault();
}, true);

/* The page behind the Me page's "Hidden" button: everything hidden, in the
   order of the program, whatever the Concluded, Days and Types filters say.
   An item is shown again by holding its +, here or in its detail. */
function renderHiddenList(c) {
  const ids = new Set(hiddenIds());
  const items = [
    ...DATA.sessions.filter(s => ids.has(s.id)),
    ...DATA.talks.filter(t => ids.has(t.id)),
  ].sort((a, b) => cmpTs(a.start_ts, b.start_ts));
  if (items.length) {
    const wrap = el("div", { class: "hidden-list" });
    c.appendChild(wrap);
    renderTimeGrouped(wrap, items, { alwaysAll: true, ignoreTypes: true });
  } else {
    c.appendChild(el("p", { class: "empty" }, "Nothing is hidden."));
  }
  c.appendChild(el("p", { class: "hidden-hint" },
    "Hold the + of a talk or session to hide it or show it again."));
}

/* =============================================================== */
/* time helpers                                                     */
/* =============================================================== */

/* The app's notion of "now". Normally this is the real wall clock, but a
   search of the form  NOW YYYY-MM-DD HH:MM  pins it to a fixed instant so
   time-based behavior (the "Now" group, past/upcoming filtering, the
   "today" header) can be tested even though the conference is over. A
   FAST YYYY-MM-DD HH:MM  directive does the same but then advances the
   pinned clock at one minute per real second (see applyFastOverride), so
   time-based behavior can be watched evolving. The override lives only in
   memory (module-local variables), so it lasts until the page is reloaded
   and is never persisted. See applyNowOverride / applyFastOverride. */
let _nowOverride = null;   // number (ms) when pinned, else null
let _fastTimer   = null;   // setInterval handle while FAST is running, else null

/* The current time on the conference's clock (see CONF_TZ), without the
   pinned-clock override. */
function clockNowMs() { return confClockMs(Date.now()); }

function nowMs() {
  return _nowOverride != null ? _nowOverride : clockNowMs();
}

function tsToDate(ts) { return ts ? new Date(ts) : null; }

/* Coerce a raw {id: minutes} delay map into a clean one: only entries whose
   value is a finite whole number of minutes other than 0 survive (0 means "no
   shift"). Tolerates string values (e.g. from an <input>) by rounding. Used by
   both loadState and importState so the map never carries junk. */
function sanitizeDelays(raw) {
  const out = {};
  if (raw && typeof raw === "object") {
    for (const id in raw) {
      const n = Math.round(Number(raw[id]));
      if (isFinite(n) && n !== 0) out[id] = n;
    }
  }
  return out;
}

/* Shift a local-ISO timestamp ("YYYY-MM-DDThh:mm:ss") by `minutes`, returning
   the same local-ISO format so string ordering (cmpTs) and date slicing
   (ts.slice(0,10)) keep working unchanged. A falsy ts, zero shift, or an
   unparseable value is returned untouched. */
function shiftTs(ts, minutes) {
  if (!ts || !minutes) return ts;
  const d = new Date(ts);
  if (isNaN(d.getTime())) return ts;
  d.setMinutes(d.getMinutes() + minutes);
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
       + `T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* Re-apply state.sessionDelays and state.talkDelays to the in-memory item
   timestamps. Each item keeps an immutable copy of its ORIGINAL start/end
   (cached on first run as _baseStart/_baseEnd) so this is idempotent — it
   always recomputes from the base, never compounds.

   A session's delay moves the session and all its talks. A talk's delay moves
   that talk and every talk of its session that the program starts later (so a
   talk starting at the same time, as posters do, stays put); the delays of
   several talks add up. The session then ends later by what its talks were
   delayed in all, and starts when it did.

   Each item is left with _shift, the minutes its start has moved from the
   program's. Call after loadState, after any import, and whenever a delay is
   edited, then re-render so the new times surface everywhere. */
function applyDelays() {
  const sDelays = state.sessionDelays || {};
  const tDelays = state.talkDelays || {};
  const base = (item) => {
    if (item._baseStart === undefined) item._baseStart = item.start_ts || null;
    if (item._baseEnd === undefined)   item._baseEnd   = item.end_ts   || null;
  };
  const shiftItem = (item, startBy, endBy) => {
    item.start_ts = shiftTs(item._baseStart, startBy);
    item.end_ts   = shiftTs(item._baseEnd,   endBy);
    item._shift   = startBy;
  };
  const anyTalkDelay = Object.keys(tDelays).length > 0;
  // By session: its delayed talks, each with the program's start.
  const delayedIn = new Map();
  for (const t of DATA.talks) {
    base(t);
    if (anyTalkDelay && tDelays[t.id] && t._baseStart) {
      let a = delayedIn.get(t.session_id);
      if (!a) delayedIn.set(t.session_id, a = []);
      a.push(t);
    }
  }
  for (const t of DATA.talks) {
    let by = sDelays[t.session_id] || 0;
    for (const d of (delayedIn.get(t.session_id) || [])) {
      if (d === t || (t._baseStart && t._baseStart > d._baseStart)) by += tDelays[d.id];
    }
    shiftItem(t, by, by);
  }
  for (const s of DATA.sessions) {
    base(s);
    const own = sDelays[s.id] || 0;
    let talks = 0;
    for (const d of (delayedIn.get(s.id) || [])) talks += tDelays[d.id];
    shiftItem(s, own, own + talks);
  }
}

function isPast(item) {
  const d = tsToDate(item.end_ts);
  return d && d.getTime() < nowMs();
}

/* Withdrawn — the talk was pulled from the program. Like past items, these
   can no longer be attended, so the global "Show concluded" toggle hides them
   by default and reveals them (alongside past items) when on. Sessions have no
   withdrawn flag, so this is effectively talks-only. */
function isWithdrawn(item) {
  return !!item.withdrawn;
}

/* Display title for a talk/session. Withdrawn talks get a "(WITHDRAWN)"
   prefix unless the word "withdrawn" already appears in the title (so we
   don't double up). Empty-titled withdrawn talks (the program often blanks
   out a pulled talk's title) just show "(WITHDRAWN)" on its own. */
function displayTitle(item) {
  const raw = (item && item.title) || "";
  if (isWithdrawn(item) && !/withdrawn/i.test(raw)) {
    return raw ? `(WITHDRAWN) ${raw}` : "(WITHDRAWN)";
  }
  return raw;
}

/* "In progress" — start time has passed AND end time hasn't. Items
   matching this go into a dedicated "Now" pseudo-group at the top of
   any time-grouped list, even when Show past is OFF (since they're not
   strictly past yet — they're happening right now). */
function isInProgress(item) {
  const s = tsToDate(item.start_ts);
  const e = tsToDate(item.end_ts);
  if (!s || !e) return false;
  const now = nowMs();
  return s.getTime() <= now && now < e.getTime();
}

const _DAY = ["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"];
const _MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];

// A list's day rows (and the top bar, which repeats them): "Wed · Jan 6".
function dateLabel(d) {
  return `${_DAY[d.getDay()].slice(0, 3)} · ${_MON[d.getMonth()]} ${d.getDate()}`;
}
// The day written out, where it is read once rather than scanned down a list.
function dateLabelLong(d) {
  return `${_DAY[d.getDay()]} · ${_MON[d.getMonth()]} ${d.getDate()}`;
}
function timeLabel(d) {
  let h = d.getHours();
  const m = d.getMinutes();
  const ap = h >= 12 ? "PM" : "AM";
  h = h % 12 || 12;
  return `${h}:${m.toString().padStart(2,"0")} ${ap}`;
}
/* Compact "Mon D · H:MM AM" stamp for the green pinned-clock readout. */
function clockLabel(ms) {
  const d = new Date(ms);
  return `${_MON[d.getMonth()]} ${d.getDate()} · ${timeLabel(d)}`;
}
function timeRange(item) {
  const s = tsToDate(item.start_ts), e = tsToDate(item.end_ts);
  if (s && e) return `${timeLabel(s)} – ${timeLabel(e)}`;
  if (s) return timeLabel(s);
  return "";
}
function cmpTs(a, b) {
  a = a || ""; b = b || "";
  return a < b ? -1 : a > b ? 1 : 0;
}

/* Testing hook: a search query of the form  NOW YYYY-MM-DD HH:MM  pins the
   app's notion of "now" (nowMs) to that instant until the page is reloaded,
   so the conference's time-based behavior — the "Now" group, past/upcoming
   filtering, the "today" header — can be exercised even though the real
   conference is over. A  FAST YYYY-MM-DD HH:MM  directive is the same but
   then advances the pinned clock at 1 minute per real second. The timestamp
   is interpreted in LOCAL time (same zone the start/end timestamps render in),
   matching "now" semantics elsewhere.

   parseClockDirective returns { mode, ms } for a matching query (mode is
   "NOW" or "FAST"), or null if the query isn't a clock directive. A malformed
   date after the keyword still counts as a directive (ms = NaN) so the caller
   can report it rather than fall through to an ordinary search. */
function parseClockDirective(raw) {
  const m = /^(NOW|FAST)\s+(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})$/i.exec(
    (raw || "").trim());
  if (!m) return null;
  const mode = m[1].toUpperCase();
  const [, , y, mo, da, hh, mm] = m;
  // Local-time construction (month is 0-based). Invalid components (e.g.
  // 13 for month, 25 for hour) yield an out-of-range / NaN Date, which we
  // surface as NaN so the caller can flag it.
  const d = new Date(+y, +mo - 1, +da, +hh, +mm, 0, 0);
  // Reject values that rolled over (e.g. month 13 -> next year) so a
  // nonsense date doesn't silently "work".
  if (d.getFullYear() !== +y || d.getMonth() !== +mo - 1 ||
      d.getDate() !== +da || d.getHours() !== +hh ||
      d.getMinutes() !== +mm) {
    return { mode, ms: NaN };
  }
  return { mode, ms: d.getTime() };
}

/* =============================================================== */
/* schedule toggle                                                  */
/* =============================================================== */

/* In-memory undo/redo history for schedule add/remove (Ctrl+Z / Ctrl+Y). Each
   undo entry is a TRANSACTION — an ordered list of {id, op} ops — so a bulk
   add/remove (→/← over a multi-selection) undoes in one step, while a single
   toggle is a transaction of one. Not persisted: the history resets on reload.
     _undoStack — transactions that can be undone (newest last)
     _redoStack — transactions that were undone and can be redone
     _undoBatch — when non-null, toggleScheduled appends to it instead of opening
                  a new transaction (set up by begin/endUndoBatch around a bulk op)
     _replayingSchedule — true while undo/redo replays, so toggleScheduled doesn't
                  record the replayed change back into the history */
let _undoStack = [];
let _redoStack = [];
let _undoBatch = null;
let _replayingSchedule = false;

function recordScheduleOp(id, op, from) {
  if (_replayingSchedule) return;
  const entry = { id, op, from };
  if (_undoBatch) {
    _undoBatch.push(entry);
  } else {
    _undoStack.push([entry]);
    _redoStack = [];          // a fresh user action invalidates the redo branch
  }
}
let _undoBatchDepth = 0;
function beginUndoBatch() { if (_undoBatchDepth++ === 0) _undoBatch = []; }
function endUndoBatch() {
  if (--_undoBatchDepth > 0) return;       // an inner batch: the outer one owns it
  _undoBatchDepth = 0;
  if (_undoBatch && _undoBatch.length) { _undoStack.push(_undoBatch); _redoStack = []; }
  _undoBatch = null;
}
/* Undo puts every item of the transaction back in the state it had before
   (`from`), newest change first; redo re-applies the changes in order. */
function undoSchedule() {
  if (!_undoStack.length) return;
  const tx = _undoStack.pop();
  _replayingSchedule = true;
  try {
    withDeferredRefresh(() => {
      for (let i = tx.length - 1; i >= 0; i--) setScheduleState(tx[i].id, tx[i].from);
    });
  } finally { _replayingSchedule = false; }
  _redoStack.push(tx);
  applySelection();
}
function redoSchedule() {
  if (!_redoStack.length) return;
  const tx = _redoStack.pop();
  _replayingSchedule = true;
  try {
    withDeferredRefresh(() => {
      for (const entry of tx) setScheduleState(entry.id, entry.op);
    });
  } finally { _replayingSchedule = false; }
  _undoStack.push(tx);
  applySelection();
}

/* The schedule state of one item, in the audit log's terms:
     "add"  — in the schedule itself (state.schedule);
     "skip" — a talk taken out of its scheduled session (see isSkipped);
     "del"  — neither. A talk that is on the schedule only through its session
              is "del" here: nothing is recorded for the talk itself. */
function scheduleStateOf(id) {
  if (state.schedule.includes(id)) return "add";
  return isSkipped(id) ? "skip" : "del";
}

/* Put one item in the given state ("add" | "del" | "skip"). The single place
   the schedule and its audit log are written by a user action. */
function setScheduleState(id, op) {
  const from = scheduleStateOf(id);
  if (from === op) return;
  // A session that leaves the schedule lets go of the talks that were taken
  // out of it, so adding it again brings all its talks back. They change as
  // one undo step with the session — before it, so that undo (which runs
  // backwards) re-adds the session first and then takes the talks out again.
  const sess = sessionMap[id];
  const released = (sess && op === "del")
    ? sessionTalks(sess).filter(t => isSkipped(t.id)) : [];
  // A scheduled session whose last talk is taken out goes with it: it would
  // otherwise stay on the schedule with none of its talks. (A session that
  // has no talks to begin with never comes here: it is an event in itself.)
  // The same one undo step, in the order a session's own removal has: its
  // talks let go first, then the session. Not while undo or redo replays a
  // step, which already holds every one of these changes.
  const talk = talkMap[id];
  const host = (op === "skip" && talk && talk.session_id && !_replayingSchedule
                && state.schedule.includes(talk.session_id))
    ? sessionMap[talk.session_id] : null;
  const emptied = !!host
    && sessionTalks(host).every(t => t.id === id || isSkipped(t.id));
  const batch = released.length > 0 || emptied;
  if (batch) beginUndoBatch();
  try {
    for (const t of released) writeScheduleState(t.id, "del", "skip");
    writeScheduleState(id, op, from);
    if (emptied) {
      for (const t of sessionTalks(host)) writeScheduleState(t.id, "del", "skip");
      writeScheduleState(host.id, "del", "add");
    }
  } finally {
    if (batch) endUndoBatch();
  }
  saveState();
  if (_deferScheduleRefresh) return;
  flushScheduledDom();
  refreshAfterScheduleChange();
}

function toggleScheduled(id) {
  setScheduleState(id, state.schedule.includes(id) ? "del" : "add");
}

function writeScheduleState(id, op, from) {
  const s = new Set(state.schedule);
  if (op === "add") s.add(id); else s.delete(id);
  state.schedule = [...s];
  // Record the action in the audit log so a later sync can propagate
  // it (especially deletions) instead of just unioning ids.
  state.scheduleLog = state.scheduleLog || {};
  state.scheduleLog[id] = { op, ts: Date.now() };
  // Feed the in-memory undo history (Ctrl+Z / Ctrl+Y), unless we're replaying.
  recordScheduleOp(id, op, from);

  // Targeted DOM update instead of a full render(). With thousands of talks
  // scheduled, render() is dominated by tearing down and rebuilding bubbles
  // that don't conceptually change on a single toggle.
  //
  // Left pane (#content): the bubble for this talk/session is already
  //   correct except for its .added (and possibly .partial) class and the
  //   schedule-btn aria-label. Flip in place. Session-list connectors don't
  //   depend on the schedule set, so no redraw needed.
  //
  // Right pane (#me-content): the Me pane shows ONLY scheduled items, so a
  //   bubble must be inserted or removed somewhere. Bigger but localized
  //   work, and renderMePane now benefits from the IntersectionObserver-
  //   driven fit (only visible bylines refit).
  //
  // What can change look: this item's own bubbles; for a talk, its session's
  // (the .partial ring); and for a session, every one of its talks — a
  // scheduled session shows all its talks as added (see isOnSchedule).
  invalidatePartial();
  const dirty = _dirtyScheduled || (_dirtyScheduled = new Set());
  dirty.add(id);
  const t = talkMap[id];
  if (t && t.session_id) dirty.add(t.session_id);
  const sess = sessionMap[id];
  if (sess) for (const tid of (sess.talk_ids || [])) dirty.add(tid);
}

/* ---- a scheduled session carries all its talks --------------------------
   Adding a session adds the whole session, so every talk in it is on the
   schedule too — IMPLICITLY: the talks are not written to state.schedule
   (only the session id is), they are just shown as added wherever they
   appear, with a − instead of a +.

   − on a talk of a scheduled session takes THAT talk out and leaves the
   session and its other talks as they are: the talk is SKIPPED — recorded in
   the audit log as { op: "skip" } — and from then on it is not on the
   schedule through its session: not listed on Me, not shown as added. The
   skip ends when the talk is added in its own right (+ on it), or when the
   session leaves the schedule: adding the session again brings every talk
   back. Taking out the last of a session's talks takes the session off as
   well (see setScheduleState). That second rule is also held by the timestamps, so it survives a
   sync — a skip older than the session's latest "add" does not count. */
function isSkipped(id) {
  const log = state.scheduleLog || {};
  const mine = log[id];
  if (!mine || mine.op !== "skip") return false;
  const t = talkMap[id];
  if (!t || !t.session_id || !state.schedule.includes(t.session_id)) return false;
  const sess = log[t.session_id];
  return !(sess && sess.op === "add" && Number(sess.ts) > Number(mine.ts));
}
/* Every skipped talk, for the loops that would otherwise ask per talk. */
function skippedTalkIds() {
  const log = state.scheduleLog || {};
  const out = new Set();
  for (const id in log) if (log[id] && log[id].op === "skip" && isSkipped(id)) out.add(id);
  return out;
}
/* A talk that is on the schedule only through its scheduled session. */
function isImplicit(id) {
  const t = talkMap[id];
  return !!(t && t.session_id && state.schedule.includes(t.session_id))
    && !state.schedule.includes(id) && !isSkipped(id);
}
function isOnSchedule(id) {
  return state.schedule.includes(id) || isImplicit(id);
}
/* What a press on an item's +/− does. */
function toggleOnSchedule(id) {
  const t = talkMap[id];
  if (t && t.session_id && state.schedule.includes(t.session_id)) {
    // − skips the talk, whether it was on the schedule through the session
    // or in its own right; + on a skipped talk adds it in its own right.
    setScheduleState(id, isSkipped(id) ? "add" : "skip");
  } else {
    toggleScheduled(id);
  }
}

/* Bring the left pane's existing bubbles (and an open detail head) in line
   with the schedule for the ids toggleScheduled marked dirty: .added,
   .implicit, .partial and the +/− label. */
let _dirtyScheduled = null;
function flushScheduledDom() {
  const dirty = _dirtyScheduled;
  _dirtyScheduled = null;
  if (!dirty || !dirty.size) return;
  const sched = new Set(state.schedule);
  const skipped = skippedTalkIds();
  const partial = partialSessionIds();
  const lookOf = (id) => {
    const t = talkMap[id];
    const explicit = sched.has(id);
    const implicit = !explicit && !skipped.has(id)
      && !!(t && t.session_id && sched.has(t.session_id));
    return { t, implicit, added: explicit || implicit };
  };
  const apply = (b) => {
    const id = b.dataset.bubbleId;
    const look = lookOf(id);
    b.classList.toggle("added", look.added);
    b.classList.toggle("implicit", look.implicit);
    b.classList.toggle("partial", !look.t && !look.added && partial.has(id));
    const btn = b.querySelector(".schedule-btn");
    if (btn) btn.setAttribute("aria-label",
      look.added ? "Remove from schedule" : "Add to schedule");
  };
  if (dirty.size > 6) {
    // A session toggle touches all its talks: one pass beats a query per id.
    document.querySelectorAll("#content .bubble[data-bubble-id]").forEach(b => {
      if (dirty.has(b.dataset.bubbleId)) apply(b);
    });
  } else {
    for (const id of dirty) {
      document.querySelectorAll(
        `#content .bubble[data-bubble-id="${CSS.escape(id)}"]`
      ).forEach(apply);
    }
  }
  // A detail view (talk or session) for a dirty id: its header's .dh-add
  // button flips too. The head is identified by data-detail-id (annotated in
  // renderTalkDetail / buildSessionHead).
  document.querySelectorAll("#content .detail-head[data-detail-id]").forEach(head => {
    if (!dirty.has(head.dataset.detailId)) return;
    const dh = head.querySelector(".dh-add");
    if (!dh) return;
    const look = lookOf(head.dataset.detailId);
    dh.classList.toggle("added", look.added);
    dh.classList.toggle("implicit", look.implicit);
    dh.setAttribute("aria-label", look.added ? "Remove from schedule" : "Add to schedule");
  });
  // A search's add-all circle reads the whole result set afresh.
  refreshAddAllButtons();
  refreshClashMarks();
}

/* Run several schedule changes as one: the targeted updates and the Me
   redraw happen once, after the last of them. Nests. */
function withDeferredRefresh(fn) {
  if (_deferScheduleRefresh) { fn(); return; }
  _deferScheduleRefresh = true;
  try { fn(); } finally { _deferScheduleRefresh = false; }
  if (!_dirtyScheduled) return;            // nothing actually changed
  flushScheduledDom();
  refreshAfterScheduleChange();
}

/* What a schedule change needs redrawn beyond the targeted updates above.
   withDeferredRefresh holds it back so several toggles redraw once. */
let _deferScheduleRefresh = false;
function refreshAfterScheduleChange() {
  // Re-render the Me pane (right pane on wide layouts).
  if (isWide()) {
    renderMePane();
  } else if (state.activeTab === "me") {
    // Narrow + the active tab IS Me: the left list shows the schedule and
    // must reflect insertion/removal. Fall back to a full render here.
    render();
    return;
  }

  refreshTypesPanel();
}

/* ---- what adding an item would collide with ------------------------------
   The + of an item that is not on the schedule has a red ring when adding it
   would make a conflict (wouldConflict), and its menu offers to add it in
   place of what it would collide with (conflictsOfAdding, addInPlaceOf).

   The rule is the Me schedule's (meConflictGroups): two items collide when
   their [start, end) ranges intersect; a session and its talks are one
   commitment; and a session whose talks carry the timing is stood in for by
   its talks. Unlike the marks on Me, this looks at the whole schedule,
   whatever the Past and Days filters leave out. */
let _schedAtoms = null;               // what is on the schedule, as time ranges
const _wouldConflict = new Map();     // id -> boolean, until the schedule changes
function invalidateClashes() { _schedAtoms = null; _wouldConflict.clear(); }
function scheduleAtoms() {
  if (_schedAtoms) return _schedAtoms;
  const skipped = skippedTalkIds();
  const atoms = [];
  const push = (it, family) => {
    const st = tsToDate(it.start_ts), en = tsToDate(it.end_ts);
    if (!st || !en) return;
    atoms.push({ item: it, family, start: st.getTime(), end: en.getTime(), maxEnd: 0 });
  };
  const covered = new Set();          // talks standing in for their scheduled session
  for (const id of state.schedule) {
    const s = sessionMap[id];
    if (!s) continue;
    if (sessionTalksCarryTiming(s)) {
      for (const t of sessionTalks(s)) {
        if (skipped.has(t.id)) continue;
        covered.add(t.id); push(t, s.id);
      }
    } else {
      push(s, s.id);
    }
  }
  for (const id of state.schedule) {
    const t = talkMap[id];
    if (t && !covered.has(id)) push(t, t.session_id || id);
  }
  // By start, each with the latest end so far: a search can stop early.
  atoms.sort((a, b) => a.start - b.start);
  let m = -Infinity;
  for (const a of atoms) { m = Math.max(m, a.end); a.maxEnd = m; }
  return (_schedAtoms = atoms);
}
/* The scheduled items that adding `item` would collide with, in the order of
   the program; none for an item that is on the schedule already. */
function conflictsOfAdding(item) {
  if (!item || isOnSchedule(item.id)) return [];
  const atoms = scheduleAtoms();
  if (!atoms.length) return [];
  const family = item.session_id || item.id;
  // What adding it puts on the schedule: itself, or for a session whose talks
  // carry the timing, those talks.
  const mine = (!item.session_id && sessionTalksCarryTiming(item)) ? sessionTalks(item) : [item];
  const hit = new Set();
  for (const it of mine) {
    const sd = tsToDate(it.start_ts), ed = tsToDate(it.end_ts);
    if (!sd || !ed) continue;
    const st = sd.getTime(), en = ed.getTime();
    // The atoms that start before this one ends...
    let lo = 0, hi = atoms.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (atoms[mid].start < en) lo = mid + 1; else hi = mid;
    }
    // ...and of those, the ones that end after it starts.
    for (let i = lo - 1; i >= 0 && atoms[i].maxEnd > st; i--) {
      if (atoms[i].end > st && atoms[i].family !== family) hit.add(atoms[i]);
    }
  }
  return [...hit].sort((a, b) => a.start - b.start).map(a => a.item);
}
function wouldConflict(item) {
  let v = _wouldConflict.get(item.id);
  if (v === undefined) {
    v = conflictsOfAdding(item).length > 0;
    _wouldConflict.set(item.id, v);
  }
  return v;
}
/* Add `item` and take `clashes` (from conflictsOfAdding) off the schedule, as
   one step: one redraw, one undo. Each is taken off the way its own − would:
   a talk of a scheduled session is taken out of that session, which stays. */
function addInPlaceOf(item, clashes) {
  beginUndoBatch();
  try {
    withDeferredRefresh(() => {
      for (const c of clashes) if (isOnSchedule(c.id)) toggleOnSchedule(c.id);
      if (!isOnSchedule(item.id)) toggleOnSchedule(item.id);
    });
  } finally { endUndoBatch(); }
  flashToast(clashes.length === 1 ? "Added in place of 1 item."
                                  : "Added in place of " + clashes.length + " items.");
}
/* The rings on the +s, read afresh: a change to the schedule can turn the
   ring of any item on or off. Every drawn bubble of the list, and an open
   detail's circle. */
function refreshClashMarks() {
  document.querySelectorAll("#content .bubble[data-bubble-id]").forEach(b => {
    const it = talkMap[b.dataset.bubbleId] || sessionMap[b.dataset.bubbleId];
    b.classList.toggle("clash",
      !!it && !b.classList.contains("added") && wouldConflict(it));
  });
  document.querySelectorAll("#content .detail-head[data-detail-id] .dh-add").forEach(dh => {
    const id = dh.closest(".detail-head").dataset.detailId;
    const it = talkMap[id] || sessionMap[id];
    dh.classList.toggle("clash",
      !!it && !dh.classList.contains("added") && wouldConflict(it));
  });
}

/* ---- conflicts between a scheduled session and something else ----------
   A scheduled session is one bubble on the Me schedule until it is opened up
   (a tap — see renderMe), so when it collides with another scheduled item a
   mark on it could only say "somewhere in this (often long)
   session". Instead, a session that has a conflict is opened up
   automatically: ALL its talks are listed under it, and the conflict is
   marked only on the individual talks that overlap.

   That only helps when the talks carry the timing — at least two different
   start times. A poster session (every poster spans the whole session), a
   single-talk session or one with untimed talks stays a single bubble and
   conflicts as a whole, as before. */
function sessionTalks(s) {
  return ((s && s.talk_ids) || []).map(tid => talkMap[tid]).filter(Boolean);
}
const _talksCarryTiming = new Map();
function sessionTalksCarryTiming(s) {
  if (!s) return false;
  let v = _talksCarryTiming.get(s.id);
  if (v === undefined) {
    const starts = new Set(sessionTalks(s)
      .filter(t => t.start_ts && t.end_ts).map(t => t.start_ts));
    v = starts.size >= 2;
    _talksCarryTiming.set(s.id, v);
  }
  return v;
}

/* Which scheduled sessions are opened up on the Me schedule, and which of
   their talks are therefore shown without being in the schedule themselves.
   Works on what the Me list would actually show (Concluded toggle, Day
   selector), with the same overlap rule as meConflictGroups: [start, end)
   ranges intersect, and a session and its own talks are one commitment. */
function meConflictModel() {
  const sched = new Set(state.schedule);
  // A talk taken out of its session (isSkipped) is not being attended: it
  // neither collides with anything nor shows when the session is opened up.
  const skipped = skippedTalkIds();
  const visible = (it) =>
    (state.showPast || (!isPast(it) && !isWithdrawn(it))) && passesDayFilter(it);
  const atoms = [];           // the units that can collide
  const push = (it, key, owner) => {
    const st = tsToDate(it.start_ts), en = tsToDate(it.end_ts);
    if (!st || !en || !visible(it)) return;
    atoms.push({ key, owner, start: st.getTime(), end: en.getTime() });
  };
  const covered = new Set();  // talks standing in for their scheduled session
  for (const id of state.schedule) {
    const s = sessionMap[id];
    if (!s) continue;
    if (sessionTalksCarryTiming(s) && visible(s)) {
      for (const t of sessionTalks(s)) {
        if (skipped.has(t.id)) continue;
        covered.add(t.id); push(t, s.id, s.id);
      }
    } else {
      push(s, s.id, null);
    }
  }
  for (const id of state.schedule) {
    const t = talkMap[id];
    if (t && !covered.has(id)) push(t, t.session_id || id, null);
  }
  atoms.sort((a, b) => a.start - b.start);
  const expanded = new Set();
  for (let i = 0; i < atoms.length; i++) {
    for (let j = i + 1; j < atoms.length && atoms[j].start < atoms[i].end; j++) {
      if (atoms[i].key === atoms[j].key) continue;
      if (atoms[i].owner) expanded.add(atoms[i].owner);
      if (atoms[j].owner) expanded.add(atoms[j].owner);
    }
  }
  const implicit = new Set();
  for (const sid of expanded) {
    for (const t of sessionTalks(sessionMap[sid])) {
      if (!sched.has(t.id) && !skipped.has(t.id)) implicit.add(t.id);
    }
  }
  return { expanded, implicit };
}

/* Me schedule: open up / close a scheduled session (a tap on its bubble).
   `forced` — the session is open because it has a conflict (meConflictModel),
   which a tap can't close. */
function toggleMeSessionExpanded(id, forced) {
  if (forced) { flashToast("Session cannot be closed while it has a conflict."); return; }
  const set = new Set(state.meExpandedSessions || []);
  if (set.has(id)) set.delete(id); else set.add(id);
  state.meExpandedSessions = [...set];
  saveState();
  // Keep the tapped session where it is while its talks appear/disappear.
  if (isWide()) renderMePane(); else rerenderPreservingAnchor();
}

/* Sessions list: expand/collapse a session inline (show its full detail +
   talks directly under the bubble instead of navigating to a separate
   Session detail view). Multiple sessions may be open at once; the open set
   persists locally (state.expandedSessions). */
function isSessionExpanded(id) {
  return (state.expandedSessions || []).includes(id);
}

/* A session is only inline-expandable if it actually has talks to show.
   Mirrors buildSessionExpansion's emptiness test EXACTLY (resolvable talks,
   not just a non-empty talk_ids — an id might not resolve via talkMap), so the
   two never disagree about what "empty" means. A talk-less session (a meal,
   break, or other event) is NOT expandable — a tap opens its standalone detail
   view (where any `details` blurb is shown), keeping the list bubbles clean. */
function isExpandableSession(id) {
  const s = sessionMap[id];
  if (!s) return false;
  return (s.talk_ids || []).some(tid => talkMap[tid]);
}

function toggleSessionExpanded(id) {
  const opening = !isSessionExpanded(id);
  // Opening an EMPTY session would record it in expandedSessions while
  // rendering nothing (buildSessionExpansion returns null for it) — a silent
  // "open" that left no visible tree yet surfaced the Collapse All control for
  // a no-op. So refuse to OPEN an empty session. Collapsing is never blocked: a
  // previously-persisted empty id (from before this guard) must still be
  // clearable.
  if (opening && !isExpandableSession(id)) return;

  // Capture the CURRENT scroll position before we re-render. render()
  // restores state.tabStacks[...].scrollY after rebuilding the DOM; without
  // this snapshot it would restore whatever the debounced scroll handler last
  // persisted (up to 350 ms stale), which on a narrow/mobile layout — where
  // the whole window scrolls a very tall list — yanks the view wildly to an
  // old position. Snapshotting here pins the restore target to where the user
  // actually is, so expanding/collapsing keeps the tapped session in place.
  snapshotScroll();
  const set = new Set(state.expandedSessions || []);
  if (set.has(id)) set.delete(id); else set.add(id);
  state.expandedSessions = [...set];
  saveState();
  // Drop the inline-expansion connector overlay SYNCHRONOUSLY, before the
  // re-render reflows the bubbles. render() rebuilds the DOM immediately but
  // only redraws connectors in a post-layout rAF; without this, a collapsing
  // session's bubble shrinks first while the old (longer) spine is still
  // painted, so its tail flashes in the empty space for a frame. Removing it
  // up front means the line is simply gone until it's redrawn at the correct
  // length.
  const svg = document.querySelector("#session-list-connectors");
  if (svg) svg.remove();
  if (!applyExpansionInPlace([id])) render();
}

/* Open or close sessions on the Sessions list where they stand, to match
   state.expandedSessions: each of the `ids` shown there gets a fresh row,
   and its talks are put under it or taken away. Everything else in the list
   is left as it is. A big conference's list has thousands of rows and
   hundreds of day and time rows held at the top; building all of that again
   to show one session's talks takes a phone a second or more, and makes the
   held rows blink.

   `anchor` (from captureListAnchor, taken before the state changed) is put
   back afterwards, for a change that may alter the list above the fold.

   Returns false, having changed nothing, when the Sessions list is not what
   is showing or none of the sessions is in it; the caller then renders. */
function applyExpansionInPlace(ids, anchor) {
  if (state.activeTab !== "sessions" || currentTopView() !== "list") return false;
  const c = $("#content");
  if (!c) return false;
  const want = new Set(ids);
  const rows = [...c.querySelectorAll(':scope > .bubble[data-kind="session"]')]
    .filter(b => want.has(b.getAttribute("data-bubble-id")));
  if (!rows.length) return false;

  const headers = new Set();
  for (const old of rows) {
    const s = sessionMap[old.getAttribute("data-bubble-id")];
    if (!s) continue;
    // The time row this session stands under: its button says whether any
    // session at that time is open.
    let th = old.previousElementSibling;
    while (th && !th.classList.contains("time-header")) th = th.previousElementSibling;
    if (th) headers.add(th);
    // The row itself, as renderSessionsList makes it.
    const row = makeBubble(s, { inlineTime: false, expandable: true });
    forgetBylines(old);
    old.replaceWith(row);
    const below = row.nextElementSibling;
    if (below && below.classList.contains("session-expansion")) {
      forgetBylines(below);
      below.remove();
    }
    if (!s.session_id && isSessionExpanded(s.id)) {
      const exp = buildSessionExpansion(s);
      if (exp) row.after(exp);
    }
  }
  for (const th of headers) {
    const btn = th.querySelector(":scope > .th-toggle");
    if (btn && btn._bucketIds) btn.replaceWith(makeTimeToggle(btn._bucketIds));
  }

  // The corner's Expand all / Collapse all follows whether anything is open.
  const stack = state.tabStacks[state.activeTab];
  renderTopbarExtras(state.activeTab, stack[stack.length - 1]);
  applySelection();
  // Sessions that are not drawn (a long list draws only those near the
  // screen) open or close when they next are; their gaps change height now.
  { const w = winLive(); if (w) winRespace(w); }
  if (anchor) restoreListAnchor(anchor);
  updateStickyAll();
  // The new rows fit their bylines in the next frame (makeBubble asked for
  // that first); the connectors are drawn after them, on settled rows.
  requestAnimationFrame(() => {
    drawSessionListConnectors();
    updateStickyAll();
  });
  return true;
}

/* Stop watching the bylines inside `node`, which is about to leave the list
   (see observeBylineForFit); an observer would otherwise keep them. */
function forgetBylines(node) {
  const root = node.closest("#content, #me-content");
  if (!root) return;
  const obs = _bylineObservers.get(root), vis = _bylineVisible.get(root);
  if (!obs && !vis) return;
  for (const sub of node.querySelectorAll(".bubble-sub")) {
    if (obs) obs.unobserve(sub);
    if (vis) vis.delete(sub);
  }
}

/* =============================================================== */
/* DOM helpers                                                      */
/* =============================================================== */

const $  = sel => document.querySelector(sel);
const $$ = sel => document.querySelectorAll(sel);
function esc(s) {
  return (s == null ? "" : String(s))
    .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
    .replace(/"/g,"&quot;").replace(/'/g,"&#39;");
}
/* A title as HTML. Titles are plain text, but a subscript written in Unicode
   letters (the "out" of an output power, say) is drawn from whichever fonts
   the device has for each letter, and on a phone those seldom match. So a run
   of subscript characters with a letter in it is set as a real <sub>. A
   subscript of digits alone (a chemical formula's) is in every font and stays
   as it is. */
const _SUB_LETTERS = "\u2090\u2091\u2092\u2093\u2095\u2096\u2097\u2098\u2099\u209A\u209B\u209C\u1D62\u1D63\u1D64\u1D65\u2C7C";
const _SUB_OTHERS  = "\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089\u208A\u208B\u208C\u208D\u208E";
const _SUB_PLAIN = {};
[..._SUB_LETTERS].forEach((ch, i) => { _SUB_PLAIN[ch] = "aeoxhklmnpstiruvj"[i]; });
[..._SUB_OTHERS].forEach((ch, i) => { _SUB_PLAIN[ch] = "0123456789+-=()"[i]; });
const _SUB_RUN = new RegExp(
  "[" + _SUB_LETTERS + _SUB_OTHERS + "]*[" + _SUB_LETTERS + "][" + _SUB_LETTERS + _SUB_OTHERS + "]*", "g");
function titleHtml(text) {
  return esc(text).replace(_SUB_RUN,
    run => "<sub>" + [...run].map(ch => _SUB_PLAIN[ch]).join("") + "</sub>");
}
function el(tag, props = {}, children = []) {
  const e = document.createElement(tag);
  for (const k in props) {
    if (k === "class") e.className = props[k];
    else if (k === "html") e.innerHTML = props[k];
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), props[k]);
    else if (k === "data") for (const d in props.data) e.dataset[d] = props.data[d];
    else e.setAttribute(k, props[k]);
  }
  for (const c of [].concat(children)) {
    if (c == null) continue;
    e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return e;
}

/* =============================================================== */
/* bubble factory                                                   */
/* =============================================================== */

/* Memoised "partially-added" session set: sessions that are NOT in the
   schedule themselves but at least one of their talks is. Recomputed on
   every render() (cleared by invalidatePartial). */
let _partialSessionIds = null;
function invalidatePartial() { _partialSessionIds = null; invalidateClashes(); }
function partialSessionIds() {
  if (_partialSessionIds) return _partialSessionIds;
  const scheduled = new Set(state.schedule);
  const out = new Set();
  for (const s of DATA.sessions) {
    if (scheduled.has(s.id)) continue;
    const tids = s.talk_ids || [];
    for (const tid of tids) {
      if (scheduled.has(tid)) { out.add(s.id); break; }
    }
  }
  _partialSessionIds = out;
  return out;
}

/* Resolve a press on a bubble to "expand" or "detail".
     gutter — was the press left of the title (on the handle)?
   A session whose talks can be opened under it has a handle after its colour
   bar: a press on it, short or long, opens and closes the talks inline. A press on
   the rest of the row opens the session's detail, as on a talk. Talks,
   sessions shown outside the Sessions list (where inline expansion isn't
   offered and `expandable` is false) and sessions without talks have nothing
   to open and always go to their detail. The keyboard has no position: there
   a quick press stands for the handle and a held one for the row (see the
   Space/Enter handlers). */
function bubblePressAction(isTalk, expandable, emptySession, gutter) {
  if (isTalk || !expandable || emptySession) return "detail";
  return gutter ? "expand" : "detail";
}

function makeBubble(item, opts = {}) {
  const isTalk = !!item.session_id;
  // A talk of a scheduled session is on the schedule IMPLICITLY: it shows as
  // added in every view without being in state.schedule itself, and its −
  // takes just that talk out (see isOnSchedule / toggleOnSchedule).
  const explicit = state.schedule.includes(item.id);
  const implicit = isTalk && isImplicit(item.id);
  const added    = explicit || implicit;
  const onToggle = () => toggleOnSchedule(item.id);
  // Sessions only: signal "interest" when one or more of the session's
  // talks is in the schedule but the session itself isn't.
  const partial = !isTalk && !added && partialSessionIds().has(item.id);

  // In the Sessions list, a session's handle expands it inline (its
  // talks under the bubble); the rest of the bubble navigates to the Session
  // detail view. `expandable` is set by the Sessions list, and by the Me
  // schedule for its scheduled sessions — there the open/closed state and the
  // tap handler are the caller's (`opts.expanded` / `opts.onExpand`), since
  // opening a session on Me lists its talks in the schedule itself. Talks are
  // never expandable.
  const expandable = !!opts.expandable && !isTalk;
  const expanded   = expandable &&
    (opts.expanded !== undefined ? !!opts.expanded : isSessionExpanded(item.id));
  const doExpand = () => {
    if (opts.onExpand) opts.onExpand(); else toggleSessionExpanded(item.id);
  };

  // A session with no talks to drill into (a meal, break, reception, or other
  // standalone event). Hatch it so it reads as "nothing to open here" and
  // isn't mistaken for an expandable, talk-bearing session.
  const emptySession = !isTalk && !isExpandableSession(item.id);
  // The handle's strip is drawn on every session of the Sessions list and
  // (opts.well) of the Me schedule, with or without talks (see .sess-handle).
  const well = expandable || (!!opts.well && !isTalk);

  const cls = [
    "bubble",
    `clr-${item.color || "neutral"}`,
    added    ? "added"    : "",
    implicit ? "implicit" : "",
    partial  ? "partial"  : "",
    !added && wouldConflict(item) ? "clash" : "",
    expanded ? "expanded" : "",
    well ? "has-handle" : "",
    emptySession ? "empty-session" : "",
    isHidden(item) ? "hidden-item" : "",
  ].filter(Boolean).join(" ");

  const wrap = el("article", {
    class: cls,
    "data-kind": isTalk ? "talk" : "session",
    "data-bubble-id":  item.id,
    "data-session-id": isTalk ? (item.session_id || "") : "",
    onclick: (e) => {
      // A press that was held is not a tap: it opened the menu (see BUBBLE_HOLD_MS).
      if (wrap._dropClickUntil && e.timeStamp < wrap._dropClickUntil) {
        wrap._dropClickUntil = 0;
        return;
      }
      // Two-pane keyboard nav. Ctrl/Cmd-click changes the selection WITHOUT
      // interacting: plain Ctrl selects (or deselects) this one item, Ctrl+Shift
      // selects the contiguous run from the anchor to here (Shift-click-text style).
      const inLeft = isWide() && wrap.closest("#content");
      if (inLeft && (e.ctrlKey || e.metaKey)) { ctrlClickItem(item.id, e.shiftKey); return; }
      // Items are being selected by a hold (see pickStart): a tap on the row
      // selects this one too, or lets it go. Its + and its handle work as ever.
      if (wrap.closest("#content") && pickAlive()) {
        if (inAddZone(e.clientX, e.clientY)) { onToggle(); return; }
        if (bubblePressAction(isTalk, expandable, emptySession,
                              inExpandZone(e.clientX)) === "expand") { doExpand(); return; }
        pickToggle(item.id);
        return;
      }
      // A plain click drops the cursor here (single select) so the arrows /
      // Space can continue from this bubble, then interacts below.
      if (inLeft) setBubbleSelection(item.id);
      // A near-miss around the +/- button toggles the schedule instead of
      // opening the detail (see inAddZone), so it's hard to overshoot the
      // small circle and land on the bubble. The +/- circle itself has its
      // own handler (stopPropagation), so this only catches the surround.
      if (inAddZone(e.clientX, e.clientY)) { onToggle(); return; }
      // The handle opens the talks; the rest of the row goes to detail
      // (see bubblePressAction).
      const act = bubblePressAction(isTalk, expandable, emptySession,
                                    inExpandZone(e.clientX));
      if (act === "expand")  { doExpand(); return; }
      navigate(isTalk ? `talk:${item.id}` : `session:${item.id}`);
    },
  });

  // The clickable surround for the +/- button: its box grown outward by the
  // gap between the button's right edge and the bubble's right edge. A click
  // (or the start of a press) anywhere in here counts as a +/- tap, not a
  // bubble tap — measured live so it tracks the --sp text-size scaling.
  function inAddZone(x, y) {
    const btn = wrap.querySelector(".schedule-btn");
    if (!btn) return false;
    const br = btn.getBoundingClientRect();
    if (!br.width) return false;
    const wr = wrap.getBoundingClientRect();
    const pad = Math.max(0, wr.right - br.right);
    return x >= br.left - pad && x <= br.right + pad
        && y >= br.top  - pad && y <= br.bottom + pad;
  }

  // The "expand" gutter: the strip to the LEFT of the title text (the colored
  // bar, the handle and the gap after it). A click here toggles the inline
  // expand/collapse.
  // Measured live so it tracks --sp scaling and title wrap.
  function inExpandZone(x) {
    const t = wrap.querySelector(".bubble-title");
    if (!t) return false;
    return x < t.getBoundingClientRect().left;
  }

  // Only a tap goes anywhere from a bubble. A press held longer than
  // BUBBLE_HOLD_MS is not one: it opens the menu of the bubble's +/- circle
  // (see the delegated handlers near openAddMenu), and nothing more happens
  // when it is let go (onclick drops the click that the release produces,
  // which comes straight after the pointerup).
  wrap.addEventListener("pointerdown", (e) => { wrap._pressAt = e.timeStamp; });
  wrap.addEventListener("pointerup", (e) => {
    if (wrap._pressAt != null && e.timeStamp - wrap._pressAt > BUBBLE_HOLD_MS) {
      wrap._dropClickUntil = e.timeStamp + 400;
    }
    wrap._pressAt = null;
  });
  wrap.addEventListener("pointercancel", () => { wrap._pressAt = null; });
  //
  // The press is captured to THIS bubble, the same fix the +/- circles use.
  // The bubble shrinks on :active (scale about its centre), which slides its
  // edges inward; a press that landed near an edge, on the handle say, can
  // end up just outside the contracted bubble, so pointerup fires off it and
  // no click is synthesized (the tap is "missed"). Capturing routes the
  // pointer's events and the click to this bubble wherever the shrink moved
  // it. It is released on pointerup/cancel; a scroll raises pointercancel.
  if (expandable || isTalk) {
    wrap.addEventListener("pointerdown", (e) => {
      // Not the +/- circle (it has its own handler) nor the forgiving zone
      // around it, and not Ctrl/Cmd(+Shift), a select-only gesture (onclick).
      if (e.target.closest(".schedule-btn")) return;
      if (inAddZone(e.clientX, e.clientY)) return;
      if (e.ctrlKey || e.metaKey) return;
      try { wrap.setPointerCapture(e.pointerId); } catch (_) {}
    });
  }

  // Title line: just the title. The chip (location, or in session-detail the
  // talk's start time) is rendered as a standalone element pinned to the RIGHT
  // edge of the bubble, just left of the +/- button (see .bubble-loc), so the
  // title and subtitle both read cleanly from the left.
  //
  // The chip is the talk's location, or in session-detail (opts.inlineTime)
  // the talk's start time (room implied, which also lets the between-bubble
  // time-headers be dropped). The session/talk number is no longer shown on
  // bubbles — see below.
  let chipText;
  if (opts.inlineTime) {
    const sd = tsToDate(item.start_ts);
    chipText = sd ? timeLabel(sd) : "";
  } else {
    chipText = effectiveShortLocation(item);
  }
  // The session/talk number (item.id) is intentionally NOT shown on bubbles:
  // it only adds clutter in the list/schedule/search/expansion views. The id
  // is shown as the page title in the top bar when a detail view is open
  // (see pageTitleFor), which is where it's actually useful. The id remains
  // on the element as the data-bubble-id attribute for connector lookups and
  // click handling.
  const titleHTML = titleHtml(displayTitle(item));
  // The handle that opens a session's talks (see .sess-handle), with its
  // arrow only when there are talks to open. It is only drawn: which part of
  // the bubble a press landed on is worked out from where the title starts
  // (inExpandZone).
  // On the Me schedule the handle also says the session's time, over the
  // arrow (opts.leadTime, without AM or PM; see .sess-time).
  let handleEl = null;
  if (well) {
    const arrow = expandable && !emptySession;
    const time = meHandleTime(opts.leadTime);
    handleEl = el("span", {
      class: "sess-handle" + (time ? " has-time" : "") + (arrow ? " has-arrow" : ""),
      html: arrow ? HANDLE_SVG : "",
    });
    if (time) {
      handleEl.appendChild(el("span", { class: "sess-time" }, time));
      // Its handle reaches further left for a wider time (--me-g).
      wrap._meGrow = timeGrow(time);
      wrap.classList.add("timed");
      wrap.style.setProperty("--me-g", meGrowPx(wrap._meGrow) + "px");
    }
    wrap.appendChild(handleEl);
  }
  const titleEl = el("div", { class: "bubble-title", html: titleHTML });
  wrap.appendChild(titleEl);

  // Subtitle line: the time/location at the START, in the same font as the
  // author byline (no chip pill), separated from the author by a " · " dot —
  // the same separator used between names and affiliations inside the byline —
  // when both are present. subtitleFor returns "&nbsp;" as a height-reserving
  // placeholder when there's no real byline (e.g. a session with no presider),
  // so that case is treated as "no byline" and gets no trailing dot. An
  // expanded session bubble looks EXACTLY like its collapsed self — title +
  // presider subtitle. Expanding only reveals the talk bubbles beneath it; the
  // bubble's own appearance is unchanged. (The full session detail — date,
  // type, etc. — lives in the standalone Session detail view, reached by
  // a tap on the row outside its handle.)
  const subBody = subtitleFor(item);
  const hasByline = !!subBody && subBody.trim() !== "" && subBody !== "&nbsp;";
  const locPrefix = chipText
    ? `<span class="bubble-loc">${esc(chipText)}</span>` +
      (hasByline ? " · " : "")   // same plain separator the byline uses internally
    : "";
  const subHTML = locPrefix + (subBody || "");
  // A SESSION with nothing under its title — no location chip AND no presider
  // byline — skips the blank "&nbsp;" placeholder row, so its lone title sits
  // vertically centered in the normal-height bubble (justify-content:center)
  // rather than riding high with an empty line beneath it. Talks keep their
  // placeholder so their row heights stay uniform.
  const sessionNoDetail = !isTalk && !chipText && !hasByline;
  if (sessionNoDetail || !subHTML) {
    titleEl.classList.add("lone");
    if (handleEl) handleEl.classList.add("lone");
  }
  if (!sessionNoDetail && subHTML) {
    const subEl = el("div", { class: "bubble-sub", html: subHTML });
    wrap.appendChild(subEl);

    // On a narrow (mobile) viewport a long author name can push the short
    // affiliation off the end of this single clipped line. Once the bubble is
    // laid out, progressively abbreviate author first names to initials so the
    // affiliation survives. Deferred to the next frame so scrollWidth/
    // clientWidth are measurable (the bubble must be in the live DOM). The
    // time/location prefix is stashed on the element so a later re-fit (e.g.
    // after a font-size change) rebuilds the full line before re-measuring.
    //
    // We don't fit eagerly here — we hand the bubble to an IntersectionObserver
    // that fits on demand when the bubble enters the viewport (see
    // observeBylineForFit). At conference-scale data the difference is huge:
    // only the ~15 visible talks fit on creation instead of all ~1900.
    // Both talks (author byline) and sessions (presider byline) are fit lazily.
    // We stash the chip prefix and the active search context on the element so
    // the deferred fit can rebuild the line — with abbreviation AND, in search
    // views, the <span class="author-hit"> highlights — even though the global
    // _bylineSearchCtx is cleared by the time the observer fires.
    subEl._chip = locPrefix;
    subEl._searchCtx = _bylineSearchCtx;
    requestAnimationFrame(() => observeBylineForFit(subEl));
  }

  // The +/- mark is drawn with CSS pseudo-element bars (see .schedule-btn),
  // not a text glyph — text "+"/"−" don't sit on the same optical center in
  // most fonts, so they look off-center in the circle. Bars center exactly
  // and scale cleanly. The button carries no text; the bubble's `.added`
  // class drives whether it shows a plus or a minus.
  wrap.appendChild(el("button", {
    class: "schedule-btn",
    "aria-label": added ? "Remove from schedule" : "Add to schedule",
    onclick: (e) => { e.stopPropagation(); onToggle(); },
  }));

  return wrap;
}

// Returns HTML (may contain <b> tags around the speaker).
function subtitleFor(item) {
  if (item.session_id) {
    return talkByline(item);
  }
  return presiderByline(item, _bylineSearchCtx, false);
}

/* The session subtitle: presider(s) + short affiliation. Search-aware
   (highlights via `ctx`) and optionally abbreviating each presider's given
   names to initials (when `abbrev`) — the Sessions/Search analogue of the talk
   byline's fit, run lazily by fitByline so it stays cheap at conference scale.
     * multiple presiders -> "Name1 · ShortAff1, Name2 · ShortAff2"
     * single presider     -> "Name · ShortAff"
   Hits are detected PER PRESIDER on the FULL name/affiliation, so abbreviating
   the displayed name never changes which presider highlights. */
function presiderByline(item, ctx, abbrev) {
  const affilSearch = ctx && ctx.mode === "affil" ? _norm(ctx.query) : null;
  const qName       = ctx ? ctx.qName : null;

  const presiderRaw = item.presider || "";
  // De-duped short string (used for the single-presider bullet) and the
  // per-presider short list (used for the multi-presider form).
  const affDeduped = item.presider_aff_short || item.presider_aff || "";
  const affList = Array.isArray(item.presider_affs_short)
    ? item.presider_affs_short : [];

  if (!presiderRaw) {
    // No presider: keep the same non-breaking space so bubbles keep height.
    return "&nbsp;";
  }

  const names = presiderRaw.split(/;|&| and /i)
    .map(n => n.trim()).filter(Boolean);

  const nameHTML = (nm, aff) => {
    const affHit = affilSearch != null && aff &&
      _norm(aff) === affilSearch;
    const hit = affHit ||
      (qName && personNamesMatch(qName, parsePersonName(nm)));
    const d = esc(abbrev ? abbrevGivenNames(nm) : nm);
    return hit ? `<span class="author-hit">${d}</span>` : d;
  };

  let s;
  if (names.length > 1) {
    // Multiple presiders are separated by a vertical bar (the inner " · "
    // already separates each presider's name from their affiliation).
    s = names.map((nm, idx) => {
      const a = (affList[idx] || "").trim();
      return a ? `${nameHTML(nm, a)} · ${esc(a)}` : nameHTML(nm, a);
    }).join('<span class="presider-sep">|</span>');
  } else {
    const a = (affDeduped || (affList[0] || "")).trim();
    s = nameHTML(names[0] || presiderRaw, a);
    if (a) s += ` · ${esc(a)}`;
  }
  return s || "&nbsp;";
}

/* Build the ordered author list for a talk with each author's short
   affiliation(s) resolved. Source of truth is the structured `authors` list
   ([{name, insts:[n,...]}]); each author's `insts` are EXPLICIT institution
   numbers. `inst_shorts` holds the canonical short name per institution,
   parallel to `institutions` ([{n, name}]). We map each institution's explicit
   number to its short name so an author's inst number resolves correctly even
   if numbering isn't 1..N. Returns [] when there are no structured authors. */
function talkAuthorsWithAffs(item) {
  const authors = Array.isArray(item.authors) ? item.authors : [];
  if (!authors.length) return [];
  // explicit institution number -> short name
  const idxToShort = {};
  const shorts = Array.isArray(item.inst_shorts) ? item.inst_shorts : [];
  (Array.isArray(item.institutions) ? item.institutions : [])
    .forEach((inst, i) => {
      const num = (inst && inst.n != null) ? String(inst.n) : String(i + 1);
      if (shorts[i]) idxToShort[num] = shorts[i];
    });
  return authors.map(a => {
    const name = (a.name || "").trim();
    const idxs = Array.isArray(a.insts) ? a.insts.map(String) : [];
    // De-duplicate shorts while preserving order (an author can list two
    // departments at the same institution → same short name twice).
    const affs = [];
    idxs.forEach(ix => {
      const sh = idxToShort[ix];
      if (sh && !affs.includes(sh)) affs.push(sh);
    });
    return { name, affs };
  });
}

function talkByline(item) {
  return searchTalkByline(item, _bylineSearchCtx, 0);
}

/* The author byline, search-aware (highlights via `ctx`) and optionally
   abbreviating each SHOWN author's given names to initials (when `abbrev`), so
   a long byline still fits its single clipped line in SEARCH results too — the
   lazy fitter (fitByline) passes the stashed search ctx so highlights survive.
   With no name/affiliation hit it delegates to legacyTalkByline (which has its
   own finer 0..3 abbreviation levels for the non-search list views). */
function searchTalkByline(item, ctx, level = 0) {
  const affilSearch = ctx && ctx.mode === "affil" ? _norm(ctx.query) : null;
  const qName       = ctx ? ctx.qName : null;   // co-author / name probe
  if (!affilSearch && !qName) return legacyTalkByline(item, level);

  const authors = talkAuthorsWithAffs(item);
  if (!authors.length) return legacyTalkByline(item, level);

  // An author is a "hit" (the reason this talk matched) if their affiliation
  // matches an affiliation search OR their name matches a co-author search.
  const isHit = (a) =>
       (affilSearch && a.affs.some(s => _norm(s) === affilSearch))
    || (qName && personNamesMatch(qName, parsePersonName(a.name)));

  const speakerNorm = _norm(item.speaker || "");
  const isSpk = (a) => speakerNorm && _norm(a.name) === speakerNorm;
  const lastI = authors.length - 1;
  const spkI = authors.findIndex(isSpk);

  // Base shown set = the normal trio: first, last, and the speaker if it's a
  // middle author.
  const shownIdx = new Set();
  shownIdx.add(0);
  if (lastI > 0) shownIdx.add(lastI);
  if (spkI > 0 && spkI < lastI) shownIdx.add(spkI);

  // Reveal hidden middle authors that explain the match, so the highlight has
  // somewhere to land. For an AFFILIATION search, if no shown author carries
  // it, reveal the LAST middle author that does (several may share it). For a
  // CO-AUTHOR search, reveal every matching author (there's normally one).
  if (affilSearch) {
    const shownHasAff = [...shownIdx].some(i => isHit(authors[i]));
    if (!shownHasAff) {
      let lastMid = -1;
      for (let i = 1; i < lastI; i++) if (isHit(authors[i])) lastMid = i;
      if (lastMid >= 0) shownIdx.add(lastMid);
    }
  }
  if (qName) {
    authors.forEach((a, i) => { if (isHit(a)) shownIdx.add(i); });
  }

  // A matched author is brightened (author-hit). The speaker keeps its
  // underline. An author can be both (underlined + brightened).
  const order = [...shownIdx].sort((x, y) => x - y);
  // Progressive abbreviation by DISPLAY position, mirroring legacyTalkByline so
  // the last shown author is shortened last: level 1 = first shown only; level
  // 2 = all but the last shown; level 3 = all shown.
  const shorten = (k) =>
    level >= 3 || (level === 2 && k < order.length - 1) ||
    (level === 1 && k === 0);
  const fmtName = (a, k) => {
    const cls = [];
    if (isSpk(a)) cls.push("speaker");     // underline
    if (isHit(a)) cls.push("author-hit");  // white
    // Hits are detected on the FULL name above; only the displayed text is
    // shortened, so abbreviation never changes which authors highlight.
    const d = esc(shorten(k) ? abbrevGivenNames(a.name) : a.name);
    return cls.length ? `<span class="${cls.join(" ")}">${d}</span>` : d;
  };

  let html = "";
  let prev = -1;
  order.forEach((i, k) => {
    if (k === 0) { if (i > 0) html += "…"; }
    else if (i > prev + 1) html += "…";   // hidden author(s) between
    else html += ", ";                    // adjacent shown authors
    html += fmtName(authors[i], k);
    prev = i;
  });
  if (prev < lastI) html += "…";

  // Keep the normal trailing affiliation so the line still reads like the
  // usual byline. Skip the leading ", " when no names rendered at all
  // (e.g. an aff-only record), so the line doesn't begin with a stray comma.
  const tail = item.speaker_aff || item.last_aff || "";
  if (tail) html += html ? ` · ${esc(tail)}` : esc(tail);
  return html;
}

/* Abbreviate a DISPLAY name's first given name to an initial, preserving the
   rest of the name (middle names + surname) verbatim. "David Burghoff" ->
   "D. Burghoff"; "Jean-Pierre Dupont" -> "J.-Pierre Dupont"; "Burghoff, David"
   -> "Burghoff, D." (the inverted comma form is kept inverted). Returns the
   name unchanged when there's nothing safe to shorten (single token, leading
   token already a bare initial, or an unparseable form). This is display-only
   and independent of parsePersonName (which folds/strips for search). */
// Particles that travel WITH the surname rather than being given names.
// Lowercased; matched case-insensitively. Compound forms ("van der", "de la",
// "van den") are detected by walking consecutive particle tokens, so this
// flat set is enough. Single-letter "y"/"i"/"e" are connectors used in
// Iberian-style compound surnames (e.g. "García y Robles"). "bin"/"ibn"/"ben"
// cover Arabic/Hebrew patronymic forms.
const NOBILIARY_PARTICLES = new Set([
  "von","van","de","der","den","del","della","di","da","dos","das","du",
  "le","la","les","el","al","bin","ibn","ben","zu","auf","am","im","vom",
  "ten","ter","te","op","ait","aït","abu","abd","saint","st","st.",
  "y","i","e",
]);

// Initial one whitespace-free given-name token, preserving any hyphenated
// segments (e.g. "Jean-Pierre" -> "J.-P.", "Marie-Louise" -> "M.-L."). Returns
// null when the token can't be initialed (already an initial like "J.",
// contains no letters, or is a nobiliary particle that should stay lowercase
// even in the given-name region — e.g. "del" in Spanish "María del Carmen").
function _initialToken(token) {
  const t = (token || "").trim();
  if (!t) return null;
  // Already an initial like "J", "J.", "J.-P.", "J.P." — leave it.
  if (/^[A-Za-zÀ-ÿ]\.?(?:[-.][A-Za-zÀ-ÿ]\.?)*$/.test(t)) return null;
  // Particle word stuck inside the given-name region (Spanish "María del
  // Carmen", French "Marie de la Tour") — leave lowercase, don't initial.
  if (NOBILIARY_PARTICLES.has(t.toLowerCase())) return null;
  // Initial each hyphen-separated segment.
  const segs = t.split("-");
  const out = [];
  for (const seg of segs) {
    const m = seg.match(/^([A-Za-zÀ-ÿ])[A-Za-zÀ-ÿ'’]*$/);
    if (!m) return null;
    out.push(m[1] + ".");
  }
  return out.join("-");
}

// Find where the surname cluster starts in a tokenized name (array of tokens).
// The surname cluster = rightmost token + any immediately-preceding nobiliary
// particles. Returns the index of the first token belonging to the surname.
// For a single-token name returns 0 (the whole thing is the surname). A name
// that is entirely particles + surname (e.g. "van Beethoven") also returns 0,
// leaving nothing to abbreviate.
function _surnameStart(tokens) {
  if (tokens.length <= 1) return 0;
  let i = tokens.length - 1; // surname proper
  while (i - 1 >= 0 && NOBILIARY_PARTICLES.has(tokens[i - 1].toLowerCase())) {
    i--;
  }
  return i;
}

/* Initial every given-name token in a full name, preserving the surname
   cluster intact (including any leading nobiliary particles like "van"/
   "de"/"von"). Hyphenated given names get every segment initialed
   ("Jean-Pierre" -> "J.-P."). Also handles "Last, First Middle" comma form.
   Examples:
     "Maria Rossi"                -> "M. Rossi"
     "John Quincy Adams"          -> "J. Q. Adams"
     "Ludwig van Beethoven"       -> "L. van Beethoven"
     "Jean-Pierre Dupont"         -> "J.-P. Dupont"
     "Sam De Vries"               -> "S. De Vries"
     "Lucia María Núñez"          -> "L. M. Núñez"
*/
function abbrevGivenNames(name) {
  const raw = (name || "").trim();
  if (!raw) return raw;

  const ci = raw.indexOf(",");
  if (ci >= 0) {
    // "Last, First Middle" — initial each whitespace-separated token after
    // the comma.
    const afterComma = raw.slice(ci + 1);
    const ws = (afterComma.match(/^\s*/) || [""])[0];
    const given = afterComma.slice(ws.length);
    const toks = given.split(/\s+/).filter(Boolean);
    if (!toks.length) return raw;
    const out = [];
    for (const t of toks) {
      const ab = _initialToken(t);
      out.push(ab == null ? t : ab);
    }
    return raw.slice(0, ci + 1) + ws + out.join(" ");
  }

  const tokens = raw.split(/\s+/).filter(Boolean);
  if (tokens.length <= 1) return raw; // mononym — nothing to abbreviate

  const surStart = _surnameStart(tokens);
  if (surStart <= 0) return raw; // entirely particles + surname

  const givenToks = tokens.slice(0, surStart);
  const tail = tokens.slice(surStart);
  const out = [];
  let changed = false;
  for (const t of givenToks) {
    const ab = _initialToken(t);
    if (ab == null) { out.push(t); }
    else { out.push(ab); changed = true; }
  }
  if (!changed) return raw;
  return out.concat(tail).join(" ");
}

/* The normal byline for a talk: first…[speaker if middle]…last with a single
   trailing affiliation (the speaker's, else the last author's).

   `abbrevLevel` progressively shortens each author's GIVEN NAMES — first
   names AND middle names, including hyphenated segments — to make the line
   fit on mobile (see fitByline), so a long affiliation isn't the first thing
   clipped by the .bubble-sub ellipsis. Nobiliary particles like "van"/"de"/
   "von" stay with the surname and are never initialed.
     0 — full names (default)
     1 — first author's given names -> initials ("John Q. Adams" -> "J. Q. Adams")
     2 — ALSO a middle speaker's given names -> initials (when one is shown)
     3 — ALSO last author's given names -> initials
   Abbreviation is in display order (first, then a middle speaker, then last),
   independent of which author the speaker is — a first author who is also the
   speaker is still the first name shortened. The speaker's underline styling is
   preserved either way; only the visible name text is shortened. */
function legacyTalkByline(item, abbrevLevel = 0) {
  const first   = item.first_author || "";
  const last    = item.last_author  || "";
  const speaker = item.speaker      || "";
  const pos     = (item.speaker_pos == null ? -1 : item.speaker_pos);

  // A talk with one author (or where first and last resolve to the same
  // person) must show that name ONCE, not "Name…Name". Treat `last` as a
  // distinct trailing author only when it's actually a different person from
  // `first`; otherwise drop it. This makes the byline robust regardless of
  // whether the processor blanked last_author for single-author talks.
  const sameFirstLast = !last || _norm(last) === _norm(first);
  const effLast = sameFirstLast ? "" : last;

  const isFirstSpeaker = pos === 0 || _norm(speaker) === _norm(first);
  const isLastSpeaker  = effLast && (_norm(speaker) === _norm(effLast));
  const speakerIsMiddle = speaker && !isFirstSpeaker && !isLastSpeaker && effLast;

  // Apply given-name abbreviation per the level, in display order:
  //   level 1 — first author's given names
  //   level 2 — middle speaker's given names (only when speakerIsMiddle)
  //   level 3 — last author's given names
  // The speaker's underline is preserved regardless; only the visible name
  // text is shortened (so even when the first author IS the speaker, it's
  // still the first name shortened first, per the intended order). When there
  // is no middle speaker, level 2 is a no-op and the last author shortens at
  // level 3 — the fit loop simply advances through the empty level.
  const firstDisp  = (abbrevLevel >= 1) ? abbrevGivenNames(first) : first;
  const middleDisp = (abbrevLevel >= 2 && speakerIsMiddle)
    ? abbrevGivenNames(speaker) : speaker;
  const lastDisp   = (abbrevLevel >= 3 && effLast)
    ? abbrevGivenNames(effLast) : effLast;

  const fmt = (name, isSpeaker) => isSpeaker
    ? `<span class="speaker">${esc(name)}</span>`
    : esc(name);

  const parts = [];
  if (first) parts.push(fmt(firstDisp, isFirstSpeaker));
  if (speakerIsMiddle) parts.push(fmt(middleDisp, true));
  if (effLast) parts.push(fmt(lastDisp, isLastSpeaker));
  let html = parts.join("…");

  const aff = item.speaker_aff || item.last_aff || "";
  if (aff) html += html ? ` · ${esc(aff)}` : esc(aff);
  return html;
}

/* After a talk bubble's subtitle is in the live DOM, shrink author first names
   to initials if the byline overflows its single clipped line — so the short
   affiliation at the end survives instead of being the first thing the
   .bubble-sub ellipsis eats. Tries level 1 (first author -> initial), then
   level 2 (a middle speaker, when one is shown), then level 3 (last author),
   re-measuring after each and stopping as soon as it fits. `chipPrefix` is the
   leading location/time chip HTML, re-emitted on each re-render so it isn't
   dropped.

   Idempotent: it first restores the FULL byline (level 0) before measuring, so
   calling it again after a width/zoom change re-evaluates from scratch — a
   byline abbreviated when text was large goes back to full names if the text
   later shrinks enough to fit. No-op when the line already fits, when the
   bubble is a session (handled by its own presider byline), or when a search
   byline is active (those deliberately show names to explain the match). */
function bylineLevels(subEl, item) {
  // The search context the bubble was rendered under (stashed at makeBubble
  // time), so the rebuild keeps any highlights even though the global ctx is
  // gone by now.
  const ctx = subEl._searchCtx || null;
  const isTalk = !!item.session_id;
  const searchActive = !!(ctx && (ctx.qName || ctx.mode === "affil"));
  // How to (re)build the line at abbreviation level `lvl`:
  //   talk, no search -> legacyTalkByline's 0..3 progressive levels
  //   talk, search    -> search byline, level>=1 abbreviates the shown authors
  //   session         -> presider byline, level>=1 abbreviates the presiders
  const build = (lvl) => {
    if (isTalk) {
      return searchActive ? searchTalkByline(item, ctx, lvl)   // progressive 0..3
                          : legacyTalkByline(item, lvl);
    }
    return presiderByline(item, ctx, lvl >= 1);
  };
  const maxLvl = isTalk ? 3 : 1;   // talks shorten progressively; sessions 0..1
  return { build, maxLvl };
}

function fitByline(subEl, item, chipPrefix = "") {
  if (!subEl || !item) return;
  const { build, maxLvl } = bylineLevels(subEl, item);
  const overflowing = () => subEl.scrollWidth > subEl.clientWidth + 1;
  // Start from full names so repeat calls don't compound an earlier abbrev.
  subEl.innerHTML = chipPrefix + build(0);
  if (!overflowing()) return;
  for (let lvl = 1; lvl <= maxLvl; lvl++) {
    subEl.innerHTML = chipPrefix + build(lvl);
    if (!overflowing()) return;
  }
  // Still overflowing at the deepest level: leave it — CSS ellipsis handles
  // the rest.
}

/* Lazy byline fitting via IntersectionObserver.
   At conference-scale data (~1900 talks), running fitByline once per bubble
   on every font/pane change is an O(N²) layout thrash — each forced
   scrollWidth read after a synchronous innerHTML write flushes layout for
   the whole document. The fix: only fit talks the user can actually see.

   Mechanics:
     - One observer per scroll-container (#content, #me-content). Each new
       talk subtitle registers with the observer for its scroll container
       when it's added to the DOM.
     - The observer's currently-intersecting set lives in _bylineVisible.
     - A generation counter (_bylineFitGen) is bumped whenever something
       that would change a fit (font scale, pane width, window resize)
       happens. Visible subs are refit immediately; off-screen ones get
       refit when they scroll into view (the observer callback checks
       _fitGen and refits if stale).
   At small conference scales (~a few hundred talks) the old eager refit was
   already cheap; this only matters at large scales (~a few thousand talks). */
let _bylineFitGen = 0;
const _bylineObservers = new WeakMap();   // root element -> IntersectionObserver
const _bylineVisible   = new WeakMap();   // root element -> Set<subEl>

function _bylineScrollRoot(subEl) {
  let n = subEl.parentElement;
  while (n) {
    if (n.id === "content" || n.id === "me-content") return n;
    n = n.parentElement;
  }
  return null;
}

function _fitIfStale(subEl) {
  if (subEl._fitGen === _bylineFitGen) return;
  const id = subEl.parentElement
          && subEl.parentElement.getAttribute("data-bubble-id");
  const item = id ? (talkMap[id] || sessionMap[id]) : null;
  if (item) fitByline(subEl, item, subEl._chip || "");
  subEl._fitGen = _bylineFitGen;
}

/* fitByline for many lines at once: the rows of `nodes` whose line has not
   been fitted since the last change of text size or width. One line at a
   time, every measurement makes the browser lay the page out again (a write,
   then a read); here every line is written, then every line is read, so a
   batch costs at most four layouts however many rows it holds. The result
   for each line is the one fitByline gives. */
function fitBylinesTogether(nodes) {
  let todo = [];
  for (const nd of nodes) {
    if (!nd || !nd.isConnected) continue;
    for (const subEl of nd.querySelectorAll(".bubble-sub")) {
      if (subEl._chip === undefined || subEl._fitGen === _bylineFitGen) continue;
      subEl._fitGen = _bylineFitGen;
      const id = subEl.parentElement
              && subEl.parentElement.getAttribute("data-bubble-id");
      const item = id ? (talkMap[id] || sessionMap[id]) : null;
      if (!item) continue;
      const lv = bylineLevels(subEl, item);
      todo.push({ subEl, chip: subEl._chip || "", build: lv.build, max: lv.maxLvl });
    }
  }
  for (const t of todo) t.subEl.innerHTML = t.chip + t.build(0);
  for (let lvl = 1; todo.length; lvl++) {
    todo = todo.filter(t => lvl <= t.max
                         && t.subEl.scrollWidth > t.subEl.clientWidth + 1);
    for (const t of todo) t.subEl.innerHTML = t.chip + t.build(lvl);
  }
}

function _getBylineObserver(root) {
  let obs = _bylineObservers.get(root);
  if (obs) return obs;
  let visSet = _bylineVisible.get(root);
  if (!visSet) { visSet = new Set(); _bylineVisible.set(root, visSet); }
  obs = new IntersectionObserver((entries) => {
    for (const e of entries) {
      const subEl = e.target;
      if (e.isIntersecting) { visSet.add(subEl); _fitIfStale(subEl); }
      else                  { visSet.delete(subEl); }
    }
  }, { root, rootMargin: "200px 0px" });   // pre-fit a bit beyond the viewport
  _bylineObservers.set(root, obs);
  return obs;
}

/* Is the bubble currently within (or near) its scroll container's viewport?
   Mirrors the observer's rootMargin so the synchronous and lazy paths agree on
   what "visible" means. #content / #me-content are always scroll containers
   (overflow set), so the root's bounding rect IS the visible viewport — a long
   list scrolled inside it reports correctly here, not as "all visible". */
function _bylineNearViewport(subEl, root, margin) {
  const r = subEl.getBoundingClientRect();
  if (r.width === 0 && r.height === 0) return false;   // not laid out / hidden
  const rr = root.getBoundingClientRect();
  return r.bottom >= rr.top - margin && r.top <= rr.bottom + margin;
}

function observeBylineForFit(subEl) {
  const root = _bylineScrollRoot(subEl);
  if (!root) return;
  const obs = _getBylineObserver(root);   // also ensures _bylineVisible has a set
  // Fit on-screen bylines SYNCHRONOUSLY here (we run inside makeBubble's rAF,
  // before the browser paints), instead of waiting for the IntersectionObserver
  // — its first callback is delivered in a later task, AFTER one paint of the
  // full-length byline, which is the flash seen when a session expands and its
  // talk bubbles appear. Off-screen bylines are still left to the lazy observer.
  // _fitIfStale stamps _fitGen, so the observer's initial async callback for the
  // same element no-ops rather than fitting twice.
  if (_bylineNearViewport(subEl, root, 200)) {
    _bylineVisible.get(root).add(subEl);
    _fitIfStale(subEl);
  }
  obs.observe(subEl);
}

/* Tear down observers + visible sets before a container is cleared. Without
   this, observers keep strong references to their targets indefinitely
   (a subtle DOM leak across re-renders) and a re-observed root would still
   hold ghosts of the previous render. Optional `specificRoot` arg lets
   renderMePane drop just the Me-pane observer without disturbing the left. */
function disconnectBylineObservers(specificRoot) {
  const roots = specificRoot
    ? [specificRoot]
    : ["content", "me-content"].map(id => document.getElementById(id));
  for (const root of roots) {
    if (!root) continue;
    const obs = _bylineObservers.get(root);
    if (obs) { obs.disconnect(); _bylineObservers.delete(root); }
    _bylineVisible.delete(root);
  }
}

/* Re-run byline fitting on every VISIBLE talk bubble. Called after a text-
   size change or a pane resize: --fs reflows text via CSS but doesn't
   re-render bubbles, so an abbreviation chosen at the old zoom may no
   longer be right. Off-screen bubbles deferred until they scroll into
   view; the observer above handles those lazily. */
function refitAllBylines() {
  winSchedule();   // a windowed list's row heights have changed too
  if (_bylineSearchCtx) return;
  _bylineFitGen++;
  requestAnimationFrame(() => {
    for (const id of Object.keys(_wins)) {
      const w = winLive(id);
      if (w) fitBylinesTogether([w.c]);
    }
    for (const id of ["content", "me-content"]) {
      const root = document.getElementById(id);
      if (!root) continue;
      const set = _bylineVisible.get(root);
      if (!set || set.size === 0) continue;
      for (const subEl of set) _fitIfStale(subEl);
    }
  });
}

function _norm(s) {
  return (s || "").replace(/\s+/g, " ").trim().toLowerCase();
}

/* Search context for the byline. While a search-results list is rendering,
   this holds what produced the results so each talk bubble's subtitle can
   reveal WHY it matched: a co-author hidden behind "…", or the author whose
   affiliation matched an affiliation search. Null in all non-search views. */
let _bylineSearchCtx = null;

/* =============================================================== */
/* list rendering                                                   */
/* =============================================================== */

/* The global Day selector: does the item fall in the chosen range? */
function passesDayFilter(it) {
  const sel = state.selectedDates || [];
  if (!sel.length || !it.start_ts) return true;   // no filter; undated rows pass
  const day = it.start_ts.slice(0, 10);
  if (!sel.includes(day)) return false;
  const win = (state.selectedTimes || {})[day];
  return !win || itemInTimeWindow(it, win);
}

/* What an empty list says. "No results." when nothing belongs in it; when
   items do but the filters of the bar below hide every one, it says so and
   names the filters to clear: the fewest that bring something back. If more
   than one filter would do that alone, it names them as alternatives. */
function emptyListMessage(candidates, filters) {
  // Per item, the set of filters hiding it (bit i = filters[i]).
  const masks = candidates.map(it =>
    filters.reduce((m, [, hides], i) => hides(it) ? m | (1 << i) : m, 0));
  const bits = (n) => { let c = 0; for (; n; n >>= 1) c += n & 1; return c; };
  let best = [];
  for (let set = 1; set < (1 << filters.length); set++) {
    if (!masks.some(m => (m & ~set) === 0)) continue;   // clearing these shows nothing
    if (!best.length || bits(set) < bits(best[0])) best = [set];
    else if (bits(set) === bits(best[0])) best.push(set);
  }
  if (!best.length) return "No results.";
  const single = bits(best[0]) === 1;
  // One filter is enough: every filter that would do. Else the first set.
  const pick = single ? best.reduce((a, b) => a | b, 0) : best[0];
  const names = filters.filter((_, i) => pick & (1 << i)).map(([name]) => name);
  const list = names.length === 1 ? names[0]
    : names.slice(0, -1).join(", ") + (single ? " or " : " and ") + names[names.length - 1];
  return `No items here, but some items are hidden by filters. Clear the ${list} `
       + `filter${single ? "" : "s"} below to see them.`;
}

/* Room names in the order lists show them: a number inside a name counts
   as a number, so "Room 2" comes before "Room 10". */
const _roomOrder = new Intl.Collator(undefined, { numeric: true });

/* The sessions a list shows open, with their talks under them. The Sessions
   list (opts.expandable) shows the saved ones, state.expandedSessions; Find
   keeps its own for the search in hand (opts.openIds, see findBubbleOpts);
   no other list opens a session this way. */
function listOpenIds(opts) {
  if (opts.openIds) return opts.openIds();
  return new Set(opts.expandable ? state.expandedSessions || [] : []);
}
function listShowsOpen(opts, it) {
  if (it.session_id) return false;
  return opts.openIds ? opts.openIds().has(it.id)
                      : !!opts.expandable && isSessionExpanded(it.id);
}

/* A time row's text. On the Me schedule (opts.me) the row is not drawn as a
   row: it is marked for what the bubble after it (`first`) is, a talk
   (th-beside) or a session (th-in), and AM or PM is a part of its own
   (.th-ap), left out beside a talk (see the stylesheet). There every talk
   has a row of its own, also one that starts when the row before it does
   (meRowAgain). */
function addTimeRowText(th, text, opts, first) {
  const m = opts.me ? /^(.*\S)(\s+[AP]M)$/.exec(text) : null;
  const span = el("span", { class: "th-text" }, m ? m[1] : text);
  if (m) span.appendChild(el("span", { class: "th-ap" }, m[2]));
  th.appendChild(span);
  if (opts.me) th.classList.add(first && first.session_id ? "th-beside" : "th-in");
}
function meRowAgain(opts, it) { return !!opts.me && !!it.session_id; }
/* What a session's handle says of its time on the Me schedule: the text of
   its time row without AM or PM. */
function meHandleTime(label) {
  return String(label || "").replace(/\s*[AP]M$/, "");
}
/* How much wider than "0:00" a time is, in ems of its type (less than
   nothing for a narrower one). */
const _timeGrow = new Map();
let _timeGrowCtx = null;
function timeGrow(text) {
  if (_timeGrow.has(text)) return _timeGrow.get(text);
  let g = 0;
  try {
    if (!_timeGrowCtx) {
      _timeGrowCtx = document.createElement("canvas").getContext("2d");
      _timeGrowCtx.font = "600 100px " + getComputedStyle(document.body).fontFamily;
    }
    if (_timeGrowCtx.font.indexOf("100px") >= 0) {
      g = (_timeGrowCtx.measureText(text).width - _timeGrowCtx.measureText("0:00").width) / 100;
    }
  } catch (_) {}
  g = isFinite(g) ? Math.round(g * 1000) / 1000 : 0;
  _timeGrow.set(text, g);
  return g;
}
/* That, in px at the size the times have now, to a whole pixel: the
   connectors' layout goes by whole pixels (rectWithin). */
function meGrowPx(g) {
  return Math.round((g || 0) * ME_TIME_PX);
}
/* What a row of a time-grouped list is made with. On the Me schedule a
   session says its time itself, in its handle (`label`: the text of its
   time row). */
function timeGroupedBubbleOpts(it, opts, label) {
  return {
    inlineTime: !!opts.inlineTime,
    expandable: !!opts.expandable,
    leadTime: opts.me && !it.session_id ? label : "",
    ...(opts.bubbleOpts ? opts.bubbleOpts(it) : null),
  };
}

function renderTimeGrouped(container, items, opts = {}) {
  const showConcluded = !!state.showPast;
  // When the toggle is off we hide BOTH past and withdrawn items (neither can
  // still be attended — the forward-looking default); when on, everything
  // shows. `alwaysAll` (session detail / session expansion) bypasses this
  // hiding entirely: a session is the unit of visibility there, so once a
  // session is shown it lists its full agenda — past and withdrawn talks
  // included — regardless of the Concluded toggle.
  // What the list could show: hidden items (see isHidden) leave every browsing
  // list. A session's own agenda (alwaysAll) and the Me schedule
  // (ignoreHidden) keep theirs; makeBubble dims them.
  const candidates = (opts.alwaysAll || opts.ignoreHidden)
    ? items : items.filter(it => !isHidden(it));
  // The three filters of the bar under the lists, each as a test of what it
  // hides here. The Days filter is global, but bypassed for the talks of a
  // session (which set alwaysAll), as the Past filter is.
  const filters = [
    ["Past",  it => !opts.alwaysAll && !showConcluded && (isPast(it) || isWithdrawn(it))],
    ["Days",  it => !opts.alwaysAll && !passesDayFilter(it)],
    ["Types", it => !opts.ignoreTypes && isTypeHidden(it.color)],
  ];
  let filtered = candidates.filter(it => !filters.some(([, hides]) => hides(it)));
  // Find: while a session that matched is open, a talk of it that matched
  // too is listed under it with the rest, and not a second time on its own.
  if (opts.openIds) {
    const open = opts.openIds();
    const shown = new Set(filtered.filter(it => !it.session_id && open.has(it.id)).map(it => it.id));
    if (shown.size) filtered = filtered.filter(it => !(it.session_id && shown.has(it.session_id)));
  }

  if (filtered.length === 0) {
    container.appendChild(el("p", { class: "empty" }, emptyListMessage(candidates, filters)));
    return;
  }

  // Pull "in progress" items out so they render under a single sticky
  // "Now" group at the top of the list. We only do this for the normal
  // upcoming view — not for skipDateHeaders mode (detail-view session
  // listings) and not when Show concluded is on (in which case past items
  // are inline, in chronological order — pulling the live ones forward
  // would be jarring).
  let nowItems = [];
  if (!opts.skipDateHeaders && !showConcluded) {
    const live  = filtered.filter(it => isInProgress(it));
    const rest  = filtered.filter(it => !isInProgress(it));
    nowItems = live;
    filtered = rest;
  }

  // Within a single time bucket (or the conceptual "Now" bucket), reorder
  // so that:
  //   1) sessions move to the END of the bucket — keeps a session from
  //      visually appearing to belong to whatever talk sits above it when
  //      they happen to share a start time;
  //   2) any child talks present in the same bucket get pulled out of
  //      their chronological slot and placed immediately under their
  //      parent session, so the parent/child association reads clearly;
  //   3) among the sessions at the back of the bucket, sessions WITHOUT
  //      a visible connector (no scheduled child talk anywhere in the
  //      current view) come before sessions WITH one. The reasoning is
  //      that connector-bearing sessions visually expand downward into
  //      a spine + child block; putting them last keeps that block from
  //      pushing unrelated bubbles around.
  // Standalone talks (whose parent session isn't in the same bucket, or
  // which have no parent) keep their original relative order at the
  // front. The elbow connector code measures the rendered DOM, so it
  // picks up these positions automatically — no changes needed there.
  //
  // Connector detection: a session will get an elbow drawn for it iff
  // it's scheduled AND at least one of its scheduled child talks is
  // also present in the rendered view (any bucket, not just this one).
  // We precompute the set of "connector-bearing" session ids from the
  // full view input — see `connectorIds` below.
  const scheduledSet = new Set(state.schedule);
  const inViewIds    = new Set();
  for (const it of nowItems) inViewIds.add(it.id);
  for (const it of filtered) inViewIds.add(it.id);
  const connectorIds = new Set();
  // Walk every scheduled talk in the view and mark its parent session
  // as connector-bearing iff the parent itself is in the view + scheduled.
  const viewItems = nowItems.concat(filtered);
  for (const it of viewItems) {
    if (!it.session_id) continue;                   // sessions skipped
    const sid = it.session_id;
    if (!inViewIds.has(sid)) continue;              // parent not visible
    if (!scheduledSet.has(sid)) continue;           // parent not scheduled (no .added)
    // (A scheduled parent makes the talk added too, whether or not the talk
    // is in the schedule itself — unless the talk was taken out of the
    // session; see isOnSchedule.)
    if (!isOnSchedule(it.id)) continue;
    connectorIds.add(sid);
  }

  // Final tiebreak among same-time items: order by location. `numeric` makes
  // room numbers sort naturally (… Room 50 before Room 101) rather than
  // lexically; the sort is stable so equal locations keep their prior order.
  // Talks inherit their session's location via effectiveLocation.
  // A long list compares rooms tens of thousands of times each time it is
  // built. So the comparing is done by one collator made once (localeCompare
  // with options sets up a new one on every call, which was most of the cost
  // of building the Talks list), and what is compared is worked out once for
  // each item.
  const _locs = new Map(), _numKeys = new Map();
  const _locOf = (it) => {
    let v = _locs.get(it);
    if (v === undefined) _locs.set(it, v = effectiveLocation(it) || "");
    return v;
  };
  const _byLoc = (a, b) => _roomOrder.compare(_locOf(a), _locOf(b));
  // Same-time tie-break is normally by location, but when two items have titles
  // of the form "<Word> <Number> …" (a numbered series that may sit in
  // different rooms) order them by that number instead, so the series reads
  // 1, 2, 3 rather than by arbitrary room name. Requires the same leading word;
  // otherwise falls back to location.
  const _numKey = (it) => {
    let v = _numKeys.get(it);
    if (v === undefined) {
      const m = (it.title || "").match(/^(\D+?)\s*(\d+)\b/);
      v = m ? { word: m[1].trim().toLowerCase(), num: parseInt(m[2], 10) } : null;
      _numKeys.set(it, v);
    }
    return v;
  };
  const _byTie = (a, b) => {
    const ka = _numKey(a), kb = _numKey(b);
    if (ka && kb && ka.word && ka.word === kb.word) return ka.num - kb.num;
    return _byLoc(a, b);
  };

  const reorderBucket = (bucket) => {
    if (bucket.length < 2) return bucket;
    const sessionIdsHere = new Set();
    for (const it of bucket) {
      if (!it.session_id) sessionIdsHere.add(it.id);
    }
    // No sessions in this bucket (e.g. the Talks tab): just order by location.
    if (sessionIdsHere.size === 0) return [...bucket].sort(_byTie);
    const childrenOf = {};   // sessionId -> [talks in bucket]
    for (const it of bucket) {
      if (it.session_id && sessionIdsHere.has(it.session_id)) {
        (childrenOf[it.session_id] = childrenOf[it.session_id] || []).push(it);
      }
    }
    const front = [];
    const sessionsNoConn = [];   // back, first half
    const sessionsConn   = [];   // back, second half
    for (const it of bucket) {
      if (!it.session_id) continue;                              // session — defer
      if (sessionIdsHere.has(it.session_id)) continue;           // child — defer
      front.push(it);                                            // standalone talk
    }
    for (const it of bucket) {
      if (it.session_id) continue;                               // not a session
      (connectorIds.has(it.id) ? sessionsConn : sessionsNoConn).push(it);
    }
    // Order each group by location (children follow their parent below, so they
    // move with it). Standalone talks at the front are ordered by location too.
    front.sort(_byTie);
    sessionsNoConn.sort(_byTie);
    sessionsConn.sort(_byTie);
    const back = [];
    for (const s of sessionsNoConn) {
      back.push(s);
      const kids = childrenOf[s.id];
      if (kids) for (const k of kids) back.push(k);
    }
    for (const s of sessionsConn) {
      back.push(s);
      const kids = childrenOf[s.id];
      if (kids) for (const k of kids) back.push(k);
    }
    return front.concat(back);
  };

  // Apply the reorder to both "Now" (one logical bucket regardless of
  // individual start times) and the main list (bucketed by timeLabel).
  if (nowItems.length > 1) {
    nowItems = reorderBucket(nowItems);
  }
  if (filtered.length > 1) {
    // Walk `filtered` collecting runs of consecutive items sharing the
    // same day and time label, reorder each run, then concatenate. The
    // input is already sorted by start_ts, so equal-time items are already
    // adjacent — we just need to find the run boundaries. The day is part
    // of the key: in a short list (the Hidden page, say) the item after
    // one at 8:30 can be at 8:30 the next day, and those are not one run.
    const runKey = (d) => d ? d.toDateString() + " " + timeLabel(d) : null;
    const out = [];
    let i = 0;
    while (i < filtered.length) {
      const tk = runKey(tsToDate(filtered[i].start_ts));
      let j = i + 1;
      while (j < filtered.length) {
        const tkj = runKey(tsToDate(filtered[j].start_ts));
        if (tkj !== tk) break;
        j++;
      }
      const run = filtered.slice(i, j);
      out.push(...(run.length > 1 ? reorderBucket(run) : run));
      i = j;
    }
    filtered = out;
  }

  // Per-time-header expand/collapse: gather the expandable session ids in each
  // time bucket so every header can carry a button that opens/closes just the
  // sessions competing at that time. Only meaningful on the expandable Sessions
  // list; the "Now" pseudo-bucket is keyed separately. Keyed by date+time so a
  // time label repeated across days (e.g. "8:00 AM" on two mornings) stays
  // distinct.
  const NOW_BUCKET = "__now__";
  const bucketSessionIds = new Map();
  if (opts.expandable) {
    const addToBucket = (key, it) => {
      if (it.session_id) return;                 // talks don't expand
      if (!isExpandableSession(it.id)) return;
      let arr = bucketSessionIds.get(key);
      if (!arr) bucketSessionIds.set(key, arr = []);
      arr.push(it.id);
    };
    for (const it of nowItems) addToBucket(NOW_BUCKET, it);
    for (const it of filtered) {
      const d = tsToDate(it.start_ts);
      if (d) addToBucket(`${dateLabel(d)}|${timeLabel(d)}`, it);
    }
  }

  // A long browsing list is drawn a screenful at a time (see winBuild).
  if (opts.windowed
      && (container.id === "content" || container.id === "search-results"
          || container.id === "me-content")
      && nowItems.length + filtered.length >= WIN_MIN
      && winBuild(container, nowItems, filtered, opts, bucketSessionIds, NOW_BUCKET)) {
    return;
  }

  const frag = document.createDocumentFragment();
  let curDate = null, curTime = null;

  if (nowItems.length > 0) {
    // "Now" is a time-bucket WITHIN today — emit today's date header
    // first, then a "Now" time-header. This keeps the visual hierarchy
    // (date > time > items) intact instead of floating "Now" outside
    // any day.
    const todayLabel = dateLabel(new Date(nowMs()));
    frag.appendChild(el("h2", { class: "date-header" }, todayLabel));
    curDate = todayLabel;
    const th = el("h3", { class: "time-header" });
    if (opts.expandable) {
      const btn = makeTimeToggle(bucketSessionIds.get(NOW_BUCKET));
      if (btn) th.appendChild(btn);
    }
    addTimeRowText(th, "Now", opts, nowItems[0]);
    frag.appendChild(th);
    curTime = "Now";
    for (const it of nowItems) {
      if (it !== nowItems[0] && meRowAgain(opts, it)) {
        const again = el("h3", { class: "time-header" });
        addTimeRowText(again, "Now", opts, it);
        frag.appendChild(again);
      }
      frag.appendChild(makeBubble(it, timeGroupedBubbleOpts(it, opts, "Now")));
      // Inline expansion for an open session in the Now bucket — same as the
      // main loop below. Without this, tapping a "Now" session bubble fell
      // through to the non-expandable path and just opened Session detail.
      if (listShowsOpen(opts, it)) {
        const exp = buildSessionExpansion(it);
        if (exp) frag.appendChild(exp);
      }
    }
  }

  for (const it of filtered) {
    const d = tsToDate(it.start_ts);
    if (!d) continue;
    const dk = opts.skipDateHeaders ? null : dateLabel(d);
    const tk = timeLabel(d);
    if (dk && dk !== curDate) {
      frag.appendChild(el("h2", { class: "date-header" }, dk));
      curDate = dk; curTime = null;
    }
    // When inlineTime is on (session-detail), the start time lives inside
    // each bubble's location chip, so we suppress the between-bubble
    // time-headers entirely and let the bubbles abut.
    if (!opts.inlineTime && (tk !== curTime || meRowAgain(opts, it))) {
      const th = el("h3", { class: "time-header" });
      if (opts.expandable) {
        const btn = makeTimeToggle(bucketSessionIds.get(`${dk}|${tk}`));
        if (btn) th.appendChild(btn);
      }
      addTimeRowText(th, tk, opts, it);
      frag.appendChild(th);
      curTime = tk;
    }
    frag.appendChild(makeBubble(it, timeGroupedBubbleOpts(it, opts, tk)));
    // Sessions list inline expansion: when a session is open, render its
    // talk bubbles in a wrapper right beneath it. The session's own detail
    // shows inside the bubble itself; a talkless session adds nothing here.
    if (listShowsOpen(opts, it)) {
      const exp = buildSessionExpansion(it);
      if (exp) frag.appendChild(exp);
    }
  }
  container.appendChild(frag);
}

/* =============================================================== */
/* windowed lists                                                   */
/* =============================================================== */
/* A big conference's Talks list is thousands of rows. Building, styling and
   laying all of them out takes an older phone many seconds each time the
   list is shown, and scrolling it is slow for as long as they exist. So a
   long Sessions or Talks list keeps every day and time row in the page (they
   are what a fast scroll shows, and what sticks at the top) but draws only
   the rows on screen and WIN_PAD rows beyond each edge. Each run of undrawn
   rows under a time row is one .win-gap block of their height.

   Heights: a row is measured as it leaves the page and that height is what
   its gap uses, so rows scrolled past are replaced exactly. A row that has
   never been drawn counts as the average of those that have. When rows are
   drawn above the screen and turn out taller or shorter than was assumed,
   the list is scrolled by the difference, so what is on screen stays put.

   The item at the top of the screen is still recorded and restored by id
   (captureListAnchor / restoreListAnchor), which is why the list can be
   rebuilt around any item without knowing pixel positions. */
const WIN_MIN   = 120;   // lists at least this long are windowed
const WIN_PAD   = 20;    // rows kept drawn beyond each edge of the screen
const WIN_SLACK = 6;     // fewer drawn rows than this beyond an edge: move the window
const _wins = {};        // the windowed lists now drawn, by the id of what scrolls them
let _winPaneAnchor = null;   // where the Me pane's schedule is to open (renderMePane)
const _winMemo = {};     // per tab (one for Find): heights learned so far, kept across redraws
let _winRaf = 0;
let _winAtTop = false;   // true while a list is built that must open at its start

function winLive(id = "content") {
  const w = _wins[id];
  if (!w) return null;
  if (!w.c.isConnected || !w.buckets[0].head.isConnected) { delete _wins[id]; return null; }
  return w;
}
function winDrop(id) {
  const w = _wins[id];
  if (!w) return;
  w.sc.classList.remove("win-list");
  delete _wins[id];
}

/* What the measured heights depend on: the list's width and the text and
   spacing scales. Heights learned under another key are dropped. */
function winKey(c) {
  const cs = getComputedStyle(document.documentElement);
  return c.clientWidth + "|" + cs.getPropertyValue("--fs").trim()
       + "|" + cs.getPropertyValue("--sp").trim();
}

/* Build the list's day rows, time rows and gaps into `container`, then draw
   the rows around the item the list is to open on. Mirrors the full-list
   loop at the end of renderTimeGrouped. Returns false, having added nothing,
   if the list cannot be windowed (an id twice); the caller then draws it
   whole. */
function winBuild(container, nowItems, filtered, opts, bucketSessionIds, NOW_BUCKET) {
  // The rows go in `container`; what scrolls is #content, which is the
  // container itself for Sessions, Talks and Me and holds it for Find's
  // results, or the Me pane of a wide screen.
  const sc = (container.id === "content" || container.id === "me-content")
    ? container : container.closest("#content");
  if (!sc) return false;
  const viewH = sc.clientHeight || 800;
  const items = [], buckets = [], index = new Map();
  const frag = document.createDocumentFragment();
  let curDate = null, curTime = null, cur = null;
  const timeRow = (key, text, first) => {
    const th = el("h3", { class: "time-header" });
    if (opts.expandable) {
      const btn = makeTimeToggle(bucketSessionIds.get(key));
      if (btn) th.appendChild(btn);
    }
    addTimeRowText(th, text, opts, first);
    frag.appendChild(th);
    cur = { a: items.length, b: items.length, head: th, text };
    buckets.push(cur);
  };
  const add = (it) => {
    if (index.has(it.id)) return false;
    index.set(it.id, items.length);
    items.push(it);
    cur.b = items.length;
    return true;
  };
  if (nowItems.length > 0) {
    const todayLabel = dateLabel(new Date(nowMs()));
    frag.appendChild(el("h2", { class: "date-header" }, todayLabel));
    curDate = todayLabel;
    timeRow(NOW_BUCKET, "Now", nowItems[0]);
    curTime = "Now";
    for (const it of nowItems) {
      if (it !== nowItems[0] && meRowAgain(opts, it)) timeRow(NOW_BUCKET, "Now", it);
      if (!add(it)) return false;
    }
  }
  for (const it of filtered) {
    const d = tsToDate(it.start_ts);
    if (!d) continue;
    const dk = dateLabel(d), tk = timeLabel(d);
    if (dk !== curDate) {
      frag.appendChild(el("h2", { class: "date-header" }, dk));
      curDate = dk; curTime = null;
    }
    if (tk !== curTime || meRowAgain(opts, it)) {
      timeRow(`${dk}|${tk}`, tk, it);
      curTime = tk;
    }
    if (!add(it)) return false;
  }
  if (items.length < WIN_MIN) return false;

  const tab = state.activeTab, key = winKey(container);
  const memoOf = sc.id === "me-content" ? "me-pane" : sc === container ? tab : "find";
  let memo = _winMemo[memoOf];
  if (!memo || memo.key !== key) {
    memo = _winMemo[memoOf] = {
      key, heights: new Map(), learned: false,
      avg: memo ? memo.avg : 60, avgTalk: memo ? memo.avgTalk : 60, gap: memo ? memo.gap : 5,
    };
  }
  const bucketOf = new Array(items.length);
  buckets.forEach((bk, k) => { for (let i = bk.a; i < bk.b; i++) bucketOf[i] = k; });
  const w = {
    c: container, sc, opts, items, index, buckets, bucketOf, memo,
    // Find's rows say why they matched; rows drawn later must say it too.
    ctx: _bylineSearchCtx,
    lo: 0, hi: 0, open: listOpenIds(opts),
    // Author lines are fitted as rows are drawn (winShow), some twenty rows
    // before they reach the screen, so a line is never seen being shortened.
    // The first rows wait for the first winSync: the list is built before the
    // page's layout for the new view is settled.
    fresh: [], unfit: true,
  };
  for (const bk of buckets) bk.head.after(winGap(w, bk.a, bk.b));
  container.appendChild(frag);
  sc.classList.add("win-list");
  _wins[sc.id] = w;

  // Open on the item the list was last left at, if it is still in the list.
  const stack = state.tabStacks[tab], top = stack[stack.length - 1];
  const a = sc.id === "me-content" ? _winPaneAnchor
    : !_winAtTop && top && (top.view === "list" || sc !== container)
    ? top.scrollAnchor : null;
  let at = 0;
  if (a) {
    for (const id of [a.id, a.sessionId].concat(a.fallbacks || [])) {
      if (id && index.has(id)) { at = index.get(id); break; }
    }
  }
  const rows = Math.ceil(viewH / 40);
  winShow(w, Math.max(0, at - WIN_PAD), Math.min(items.length, at + rows + WIN_PAD), false);
  return true;
}

/* The height of item i's row (with its open talks, on the Sessions list):
   as measured when it was last drawn, else an estimate. */
function winEst(w, i) {
  const it = w.items[i], m = w.memo;
  const x = !it.session_id && w.open.has(it.id);
  const got = m.heights.get(it.id);
  if (got && got.x === x) return got.h;
  let h = got && !got.x ? got.h : m.avg;
  if (x) h += sessionTalks(it).length * (m.avgTalk + m.gap);
  return h;
}

function winGapHeight(w, a, b) {
  let h = (b - a - 1) * w.memo.gap;
  for (let i = a; i < b; i++) h += winEst(w, i);
  return h;
}

/* The block standing in for items [a, b). */
function winGap(w, a, b) {
  const g = document.createElement("div");
  g.className = "win-gap";
  g._a = a; g._b = b;
  g._h = winGapHeight(w, a, b);
  g.style.height = g._h + "px";
  return g;
}

const winIsBody = (nd) => nd.classList.contains("bubble")
  || nd.classList.contains("win-gap") || nd.classList.contains("session-expansion");

/* The drawn rows under bucket k's time row, in order: [{ i, row, exp }]. */
function winUnits(w, k) {
  const out = [];
  for (let nd = w.buckets[k].head.nextElementSibling; nd && winIsBody(nd);
       nd = nd.nextElementSibling) {
    if (!nd.classList.contains("bubble")) continue;
    const i = w.index.get(nd.getAttribute("data-bubble-id"));
    if (i == null) continue;
    const nx = nd.nextElementSibling;
    out.push({ i, row: nd,
               exp: nx && nx.classList.contains("session-expansion") ? nx : null });
  }
  return out;
}

/* Record a drawn row's height, top of the row to the bottom of its talks. */
function winMeasure(w, u) {
  const top = u.row.getBoundingClientRect().top;
  const bottom = (u.exp || u.row).getBoundingClientRect().bottom;
  w.memo.heights.set(w.items[u.i].id, { h: bottom - top, x: !!u.exp });
  return bottom - top;
}

function winMake(w, i) {
  const it = w.items[i], opts = w.opts;
  const ctx = _bylineSearchCtx;
  _bylineSearchCtx = w.ctx;
  let row;
  try {
    row = makeBubble(it, timeGroupedBubbleOpts(it, opts, w.buckets[w.bucketOf[i]].text));
  } finally {
    _bylineSearchCtx = ctx;
  }
  let exp = null;
  if (listShowsOpen(opts, it)) {
    exp = buildSessionExpansion(it);
  }
  return { i, row, exp };
}

/* Make the rows under bucket k's time row those of [lo, hi) that fall in
   it, with a gap for what comes before and after. Rows already there stay. */
function winLayBucket(w, k, lo, hi) {
  const bk = w.buckets[k];
  const d0 = Math.max(bk.a, lo), d1 = Math.min(bk.b, hi);
  const have = new Map(), drop = [];
  for (let nd = bk.head.nextElementSibling; nd && winIsBody(nd);
       nd = nd.nextElementSibling) {
    if (!nd.classList.contains("bubble")) { drop.push(nd); continue; }
    const i = w.index.get(nd.getAttribute("data-bubble-id"));
    const nx = nd.nextElementSibling;
    const exp = nx && nx.classList.contains("session-expansion") ? nx : null;
    if (i != null && i >= d0 && i < d1 && !have.has(i)) have.set(i, { i, row: nd, exp });
    else { drop.push(nd); if (exp) drop.push(exp); }
    if (exp) nd = exp;
  }
  for (const nd of drop) {
    if (!nd.classList.contains("win-gap")) forgetBylines(nd);
    nd.remove();
  }
  let ref = bk.head;
  const put = (nd) => { if (ref.nextElementSibling !== nd) ref.after(nd); ref = nd; };
  if (d0 >= d1) { put(winGap(w, bk.a, bk.b)); return; }
  if (bk.a < d0) put(winGap(w, bk.a, d0));
  for (let i = d0; i < d1; i++) {
    let u = have.get(i);
    if (!u) {
      u = winMake(w, i);
      w.fresh.push(u.row);
      if (u.exp) w.fresh.push(u.exp);
    }
    put(u.row);
    if (u.exp) put(u.exp);
  }
  if (d1 < bk.b) put(winGap(w, d1, bk.b));
}

/* Draw items [lo, hi) and nothing else. With `hold`, a row that is drawn
   both before and after (the first at or below the top of the screen) is
   kept where it is on screen: if the rows drawn above it are not the height
   their gap assumed, the list is scrolled by the difference. */
function winShow(w, lo, hi, hold) {
  const lo1 = w.lo, hi1 = w.hi;
  if (lo === lo1 && hi === hi1) return;
  w.open = listOpenIds(w.opts);
  const ks = new Set();
  const span = (a, b) => {
    if (b > a) for (let k = w.bucketOf[a]; k <= w.bucketOf[b - 1]; k++) ks.add(k);
  };
  span(lo1, hi1);
  span(lo, hi);

  // Read first: the heights of the rows that leave, and where the held row is.
  const viewTop = w.sc.getBoundingClientRect().top;
  let held = null, heldTop = 0;
  if (hi1 > lo1) {
    for (let k = w.bucketOf[lo1]; k <= w.bucketOf[hi1 - 1]; k++) {
      for (const u of winUnits(w, k)) {
        if (u.i < lo || u.i >= hi) { winMeasure(w, u); continue; }
        if (!hold || held) continue;
        const r = (u.exp || u.row).getBoundingClientRect();
        if (r.bottom > viewTop) { held = u.row; heldTop = u.row.getBoundingClientRect().top; }
      }
    }
  }

  w.fresh = [];
  for (const k of [...ks].sort((a, b) => a - b)) winLayBucket(w, k, lo, hi);
  w.lo = lo; w.hi = hi;
  // The Me schedule: the connectors move some rows sideways, which can change
  // their height, so they are laid out before anything is measured.
  if (w.opts.me) drawMeConnectors(w.sc);
  if (!w.unfit) fitBylinesTogether(w.fresh);
  w.fresh = [];

  if (held && held.isConnected) {
    const d = held.getBoundingClientRect().top - heldTop;
    if (Math.abs(d) > 0.5) w.sc.scrollTop += d;
  }
  // New rows take the keyboard selection, and open sessions their connectors.
  if (_selActive && _selIds.size) applySelection();
  if (w.open.size) drawSessionListConnectors();
}

/* The item at height y of the screen (drawn or not). */
function winIndexAt(w, y) {
  let lo = 0, hi = w.buckets.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    const nd = w.buckets[mid].head.nextElementSibling;
    if (nd && nd.getBoundingClientRect().top <= y) lo = mid; else hi = mid - 1;
  }
  const bk = w.buckets[lo], gap = w.memo.gap;
  for (let nd = bk.head.nextElementSibling; nd && winIsBody(nd);
       nd = nd.nextElementSibling) {
    const r = nd.getBoundingClientRect();
    if (nd.classList.contains("win-gap")) {
      if (y >= r.bottom + gap) continue;
      let i = nd._a, acc = r.top;
      while (i < nd._b - 1) {
        const h = winEst(w, i) + gap;
        if (acc + h > y) break;
        acc += h; i++;
      }
      return i;
    }
    if (nd.classList.contains("bubble")) {
      const i = w.index.get(nd.getAttribute("data-bubble-id"));
      const nx = nd.nextElementSibling;
      const bottom = nx && nx.classList.contains("session-expansion")
        ? nx.getBoundingClientRect().bottom : r.bottom;
      if (i != null && y < bottom + gap) return i;
    }
  }
  return bk.b - 1;
}

/* Set every gap to what its rows are now taken to measure: after the average
   is first learned, or after sessions that are not drawn were opened or
   closed. The first row on screen is kept where it is. */
function winRespace(w) {
  w.open = listOpenIds(w.opts);
  const viewTop = w.sc.getBoundingClientRect().top;
  let held = null, heldTop = 0;
  if (w.hi > w.lo) {
    outer:
    for (let k = w.bucketOf[w.lo]; k <= w.bucketOf[w.hi - 1]; k++) {
      for (const u of winUnits(w, k)) {
        const r = (u.exp || u.row).getBoundingClientRect();
        if (r.bottom > viewTop) {
          held = u.row; heldTop = u.row.getBoundingClientRect().top;
          break outer;
        }
      }
    }
  }
  let changed = false;
  for (const bk of w.buckets) {
    for (let nd = bk.head.nextElementSibling; nd && winIsBody(nd);
         nd = nd.nextElementSibling) {
      if (!nd.classList.contains("win-gap")) continue;
      const h = winGapHeight(w, nd._a, nd._b);
      if (Math.abs(h - nd._h) > 0.01) { nd._h = h; nd.style.height = h + "px"; changed = true; }
    }
  }
  if (changed && held && held.isConnected) {
    const d = held.getBoundingClientRect().top - heldTop;
    if (Math.abs(d) > 0.5) w.sc.scrollTop += d;
  }
  if (changed && w.open.size) drawSessionListConnectors();
  if (changed && w.opts.me) drawMeConnectors(w.sc);
}

/* The Me schedule's connectors are laid out on every row of the schedule in
   order (drawMeConnectorTree), drawn or not. A row that is not drawn takes
   part as a stand-in that answers what the layout asks of a bubble: its
   kind, its ids, and whether it is added or implicit, worked out as
   makeBubble does. */
function winMeRows(w) {
  const drawn = new Map();
  for (let nd = w.c.firstElementChild; nd; nd = nd.nextElementSibling) {
    if (!nd.classList.contains("bubble")) continue;
    const id = nd.getAttribute("data-bubble-id");
    if (w.index.has(id)) drawn.set(id, nd);
  }
  if (!w.standIns) {
    w.standIns = w.items.map((it, i) => {
      const isTalk = !!it.session_id;
      const implicit = isTalk && isImplicit(it.id);
      const added = implicit || state.schedule.includes(it.id);
      return {
        standIn: true,
        // as makeBubble's _meGrow
        _meGrow: isTalk ? 0 : timeGrow(meHandleTime(w.buckets[w.bucketOf[i]].text)),
        colour: it.color || "neutral",
        dataset: { kind: isTalk ? "talk" : "session", bubbleId: it.id,
                   sessionId: isTalk ? (it.session_id || "") : "" },
        classList: {
          contains: (c) => (c === "added" && added) || (c === "implicit" && implicit),
          add() {}, remove() {},
        },
        style: {},
      };
    });
  }
  return w.items.map((it, i) => drawn.get(it.id) || w.standIns[i]);
}

/* Where item i's row would be in `content`, going by the gap that stands in
   for it; `left` and `right` are its edges, which the caller knows. */
function winStandInRect(w, content, i, left, right) {
  const bk = w.buckets[w.bucketOf[i]], gap = w.memo.gap;
  for (let nd = bk.head.nextElementSibling; nd && winIsBody(nd);
       nd = nd.nextElementSibling) {
    if (!nd.classList.contains("win-gap") || i < nd._a || i >= nd._b) continue;
    let top = rectWithin(content, nd).top;
    for (let j = nd._a; j < i; j++) top += winEst(w, j) + gap;
    return { top, bottom: top + winEst(w, i), left, right };
  }
  const r = rectWithin(content, bk.head);
  return { top: r.bottom, bottom: r.bottom, left, right };
}

/* Take the average row height (and the gap between rows) from the rows now
   drawn; done once for each width and text size. */
function winLearn(w) {
  const m = w.memo;
  let sum = 0, n = 0, tsum = 0, tn = 0, gap = null;
  for (let k = w.bucketOf[w.lo]; k <= w.bucketOf[w.hi - 1]; k++) {
    for (const u of winUnits(w, k)) {
      if (gap == null) gap = parseFloat(getComputedStyle(u.row).marginTop) || 0;
      if (u.exp) {
        const kids = u.exp.querySelectorAll(".bubble").length;
        if (kids) { tsum += u.exp.getBoundingClientRect().height / kids; tn++; }
        continue;
      }
      const h = winMeasure(w, u);
      if (h > 0) { sum += h; n++; }
    }
  }
  if (!n) return;
  m.learned = true;
  if (gap != null) m.gap = gap;
  m.avg = sum / n;
  m.avgTalk = tn ? Math.max(1, tsum / tn - m.gap) : m.avg;
  winRespace(w);
}

/* Bring the drawn rows in line with what the screen shows now. Runs after
   every scroll (one frame later) and after the list is put in place. */
function winSync() {
  for (const id of Object.keys(_wins)) {
    const w = winLive(id);
    if (w && w.hi > w.lo) winSyncOne(w);
  }
}
function winSyncOne(w) {
  const key = winKey(w.c);
  if (key !== w.memo.key) {            // width or text size changed
    w.memo.key = key; w.memo.heights.clear(); w.memo.learned = false;
  }
  const cr = w.sc.getBoundingClientRect();
  if (!cr.height) return;
  if (w.unfit) { w.unfit = false; fitBylinesTogether([w.c]); }
  if (!w.memo.learned) winLearn(w);
  const n = w.items.length;
  const firstK = winUnits(w, w.bucketOf[w.lo]), lastK = winUnits(w, w.bucketOf[w.hi - 1]);
  const first = firstK[0], last = lastK[lastK.length - 1];
  if (first && last) {
    const slack = WIN_SLACK * (w.memo.avg + w.memo.gap);
    const above = cr.top - first.row.getBoundingClientRect().top;
    const below = (last.exp || last.row).getBoundingClientRect().bottom - cr.bottom;
    if ((w.lo === 0 || above >= slack) && (w.hi === n || below >= slack)) return;
  }
  const i0 = winIndexAt(w, cr.top), i1 = winIndexAt(w, cr.bottom);
  winShow(w, Math.max(0, i0 - WIN_PAD), Math.min(n, i1 + 1 + WIN_PAD), true);
}

function winSchedule() {
  if (_winRaf || !Object.keys(_wins).length) return;
  _winRaf = requestAnimationFrame(() => { _winRaf = 0; winSync(); });
}

/* Make sure the first of `ids` that is in the list is drawn, moving the
   window to it if it is not (see restoreListAnchor). */
function winReveal(ids, where = "content") {
  const w = winLive(where);
  if (!w) return;
  for (const id of ids) {
    if (!id || !w.index.has(id)) continue;
    const i = w.index.get(id);
    if (i < w.lo || i >= w.hi) {
      const rows = Math.ceil((w.sc.clientHeight || 800) / 40);
      winShow(w, Math.max(0, i - WIN_PAD), Math.min(w.items.length, i + rows + WIN_PAD), false);
    }
    return;
  }
}

function renderSessionsList(c) {
  renderTimeGrouped(c, DATA.sessions, { expandable: true, windowed: true });
  appendListHint(c);
}
function renderTalksList(c) {
  renderTimeGrouped(c, DATA.talks, { windowed: true });
  appendListHint(c);
}

/* Static footer note at the bottom of the Sessions and Talks lists naming the
   one press a person may not find alone: a hold on an item, which opens a
   small menu (see openAddMenu). A list with no rows has nothing to hold, and
   gets no note. */
function appendListHint(c) {
  if (!c.querySelector(".bubble")) return;
  c.appendChild(el("div", { class: "sess-list-hint" }, "Hold an item for more options"));
}

/* =============================================================== */
/* graphics tuning                                                  */
/* =============================================================== */
/* A tool for whoever is adjusting the look of the bubbles, not for attendees.
   Typing one of TUNE_CODES into Find opens a small window with a slider for each of
   the bubble's numbers (the --g-* variables in the stylesheet); moving one
   changes the page behind it at once. The values are kept in this browser
   (TUNE_KEY, shared by every conference's app opened from the same place)
   until "Reset all", so they survive a reload and can be looked at on every
   page; the window's text box lists what differs from the built-in values,
   to be copied into the builder.

   The second code is a plain word, which a phone's keyboard enters in one
   stroke (and may capitalise and follow with a space: neither matters).

   The window also has the app's testing controls as buttons: light or dark
   (setThemeOverride), and the pinned and the fast clock that Find's NOW and
   FAST lines set (tuneSetClock). Neither is kept: a reload returns to the
   device's look and the real clock.

   Each entry: [group, variable, label, min, max, step, unit]. */
const TUNE_CODES = ["/tune", "tinker"];
const TUNE_KEY  = "conference.tune.v1";
const TUNE_VARS = [
  ["Bar and handle", "--g-sess-bar", "Session bar", 0, 16, 0.5, "px"],
  ["Bar and handle", "--g-talk-bar", "Talk bar", 0, 12, 0.5, "px"],
  ["Bar and handle", "--g-well", "Handle width", 0, 44, 0.5, "px"],
  ["Bar and handle", "--g-well-op", "Handle tint", 0, 1, 0.01, ""],
  ["Bar and handle", "--g-arrow", "Arrow size", 6, 26, 0.5, "px"],
  ["Bar and handle", "--g-arrow-op", "Arrow strength", 0, 1, 0.05, ""],
  ["Where text starts", "--g-sess-text", "Session: bar to text", 0, 50, 0.5, "px"],
  ["Where text starts", "--g-text", "Session with no handle: bar to text", 0, 40, 0.5, "px"],
  ["Where text starts", "--g-talk-text", "Talk: bar to text", 0, 40, 0.5, "px"],
  ["Talks under a session", "--g-indent", "Indent", 0, 50, 0.5, "px"],
  ["Talks under a session", "--g-me-pad", "Me: from a time to its handle's edge, either side", 0, 12, 0.5, "px"],
  ["Talks under a session", "--g-me-arrow", "Me: from a session's time down to its arrow", 0, 14, 0.5, "px"],
  ["Talks under a session", "--g-spine", "Connector: in from the bar's edge", 0, 40, 0.5, "px"],
  ["Talks under a session", "--g-spine-detail", "Connector in Session view: in from the card's edge", 0, 40, 0.5, "px"],
  ["Talks under a session", "--g-spine-passing", "Connector on Me that passes a session: in from the bar's edge", 0, 40, 0.5, "px"],
  ["Talks under a session", "--g-chip-blur", "Backing behind a time or label: blur", 0, 10, 0.1, "px"],
  ["Talks under a session", "--g-chip-op", "Backing behind a time or label: strength", 0, 1, 0.01, ""],
  ["Bubble", "--radius-base", "Corner radius", 0, 22, 0.5, "px"],
  ["Bubble", "--g-gap", "Gap between bubbles", 0, 18, 0.5, "px"],
  ["Bubble", "--g-pad-y", "Capitals to top, baseline to bottom", 0, 22, 0.5, "px"],
  ["Bubble", "--g-min-h", "Least height", 20, 80, 1, "px"],
  ["Bubble", "--g-pad-r", "Room kept for the +", 30, 90, 1, "px"],
  ["Day and time rows", "--g-gap-bubble-time", "Bubble to the next time", 0, 24, 0.5, "px"],
  ["Day and time rows", "--g-gap-time-bubble", "Time to the next bubble", 0, 24, 0.5, "px"],
  ["Day and time rows", "--g-gap-date-time", "Day to its first time", 0, 24, 0.5, "px"],
  ["Day and time rows", "--g-gap-bubble-date", "Bubble to the next day", 0, 24, 0.5, "px"],
  ["Plus button", "--g-plus", "Size", 20, 56, 0.5, "px"],
  ["Plus button", "--g-plus-r", "From the right edge", 0, 24, 0.5, "px"],
  ["Rings", "--g-ring", "Ring", 0, 4, 0.25, "px"],
  ["Rings", "--g-ring-thin", "Thin ring", 0, 4, 0.25, "px"],
  ["Type", "--g-sess-title", "Session title", 10, 22, 0.25, "px"],
  ["Type", "--g-me-time", "Me: a session's or a talk's time", 8, 14, 0.25, "px"],
  ["Type", "--g-title", "Talk title", 10, 22, 0.25, "px"],
  ["Type", "--g-sub", "Second line", 8, 18, 0.25, "px"],
  ["Type", "--g-sub-gap", "Gap above the second line", 0, 10, 0.5, "px"],
  ["Pills", "--g-pill-r", "Corner radius (Find's suggestions and kind tag)", 0, 20, 0.5, "px"],
  ["Top bar", "--g-top-h", "Height", 36, 56, 1, "px"],
  ["Top bar", "--g-tuck", "List reaches up under it by", 0, 24, 1, "px"],
  ["Top bar", "--g-top-lift", "Title and buttons: up by", 0, 8, 0.5, "px"],
];
// The built-in values, read from the stylesheet before anything is changed.
const TUNE_DEFAULTS = {};
let tuneValues = {};
// The connectors' own copy of --g-spine (see the connector drawing).
let SPINE_INSET = 13.5;
// And of --g-spine-detail, for a session's own view.
let SPINE_INSET_DETAIL = 11;
// And of --g-spine-passing, for a connector on Me with a session alongside it.
let SPINE_INSET_PASSING = 2.5;
// And of --g-chip-blur and --g-chip-op, for the blurred backing behind a label
// that a connector passes (see addFadeChip): the blur's standard deviation in
// px, and the backing's opacity.
let FADE_BLUR_STD = 3.2;
let FADE_OPACITY = 1;
// What the Me schedule adds to the handle's width (--me-x in the stylesheet;
// worked out by fitTextMetrics): the handle's arrow, and the spine under it,
// are half of it further in.
let ME_X = 7;
// The size of a time on the Me schedule, in px (--g-me-time at the text size).
let ME_TIME_PX = 11;
// How far under a talk's top the baseline of the time beside it is, which is
// its title's (worked out by fitTextMetrics): a session's connector comes
// into a talk of one line halfway from there to the talk's bottom
// (drawMeConnectorTree).
let ME_BASE_Y = 22;
// A bubble's lines of text as fitTextMetrics measured them, in px: how far
// under its box's top a title line's baseline is (tBase), how far a capital
// rises above it (tCap) and how tall the line is (tLh); the first two for the
// line under the title (bBase, bCap). A session's connector comes into a talk
// on its second line by these.
let ME_LINES = null;
let _tuneRelayout = null;

function applyTune() {
  const root = document.documentElement;
  for (const v of TUNE_VARS) {
    const k = v[1];
    if (k in tuneValues) root.style.setProperty(k, tuneValues[k] + v[6]);
    else root.style.removeProperty(k);
  }
  SPINE_INSET = ("--g-spine" in tuneValues) ? tuneValues["--g-spine"] : TUNE_DEFAULTS["--g-spine"];
  SPINE_INSET_DETAIL = ("--g-spine-detail" in tuneValues) ? tuneValues["--g-spine-detail"] : TUNE_DEFAULTS["--g-spine-detail"];
  SPINE_INSET_PASSING = ("--g-spine-passing" in tuneValues) ? tuneValues["--g-spine-passing"] : TUNE_DEFAULTS["--g-spine-passing"];
  FADE_BLUR_STD = ("--g-chip-blur" in tuneValues) ? tuneValues["--g-chip-blur"] : TUNE_DEFAULTS["--g-chip-blur"];
  FADE_OPACITY = ("--g-chip-op" in tuneValues) ? tuneValues["--g-chip-op"] : TUNE_DEFAULTS["--g-chip-op"];
  fitTextMetrics();
}
function saveTune() {
  try {
    if (Object.keys(tuneValues).length) localStorage.setItem(TUNE_KEY, JSON.stringify(tuneValues));
    else localStorage.removeItem(TUNE_KEY);
  } catch (_) {}
  applyTune();
  // What the page measured (connectors, fitted names, the bottom bar) is redone
  // the way it is after the window changes size.
  clearTimeout(_tuneRelayout);
  _tuneRelayout = setTimeout(() => window.dispatchEvent(new Event("resize")), 40);
}
(function initTune() {
  const cs = getComputedStyle(document.documentElement);
  for (const v of TUNE_VARS) TUNE_DEFAULTS[v[1]] = parseFloat(cs.getPropertyValue(v[1]));
  try {
    const saved = JSON.parse(localStorage.getItem(TUNE_KEY) || "{}");
    for (const v of TUNE_VARS) {
      const n = saved ? saved[v[1]] : undefined;
      if (typeof n === "number" && isFinite(n) && n !== TUNE_DEFAULTS[v[1]]) tuneValues[v[1]] = n;
    }
  } catch (_) {}
  applyTune();
})();
/* Measures the room a line of a bubble's text has above its capitals and
   below its baseline (see .bubble-title), for each of the bubble's text
   styles at its own size, and sets the --trim-* variables to it. A line of
   that style is laid out off screen with a box of no size standing on its
   baseline, which says where the baseline is; how far a capital rises above
   it is asked of the font. Run again whenever a size may have changed (the
   text size setting, the tuning panel): a browser may put a baseline on a
   whole pixel, differently at each size. A measure that fails or is not
   believable leaves the stylesheet's own figure in place. */
function fitTextMetrics() {
  // [name in the variables, type size, line height, weight]
  const styles = [
    ["t", "calc(var(--g-title) * var(--fs))", "var(--lh-title)", 600],
    ["s", "calc(var(--g-sess-title) * var(--fs))", "var(--lh-title)", 600],
    ["b", "calc(var(--g-sub) * var(--fs))", "var(--lh-sub)", 400],
  ];
  const root = document.documentElement;
  const put = (k, n) => {
    if (isFinite(n) && n > -3 && n < 30) root.style.setProperty(k, (Math.round(n * 100) / 100) + "px");
    else root.style.removeProperty(k);
  };
  let host = null, capTitle = NaN;
  const lines = {};
  try {
    host = document.createElement("div");
    host.style.cssText = "position:absolute;left:-9999px;top:0;visibility:hidden;white-space:nowrap;";
    document.body.appendChild(host);
    const cv = document.createElement("canvas").getContext("2d");
    for (const [k, size, lh, weight] of styles) {
      const box = document.createElement("div");
      box.style.cssText = "font-size:" + size + ";line-height:" + lh + ";font-weight:" + weight + ";";
      const mark = document.createElement("span");
      mark.style.cssText = "display:inline-block;width:0;height:0;vertical-align:baseline;";
      box.appendChild(mark);
      box.appendChild(document.createTextNode("x"));
      host.appendChild(box);
      const r = box.getBoundingClientRect(), y = mark.getBoundingClientRect().bottom;
      const cs = getComputedStyle(box);
      cv.font = weight + " 200px " + cs.fontFamily;
      const cap = cv.measureText("H").actualBoundingBoxAscent / 200 * parseFloat(cs.fontSize);
      put("--trim-" + k + "-top", y - r.top - cap);
      put("--trim-" + k + "-bot", r.bottom - y);
      if (k === "t") { capTitle = cap; lines.tBase = y - r.top; lines.tCap = cap; lines.tLh = r.height; }
      if (k === "b") { lines.bBase = y - r.top; lines.bCap = cap; }
    }
    const believable = (n, hi) => isFinite(n) && n > 2 && n < hi;
    ME_LINES = believable(lines.tBase, 80) && believable(lines.tCap, 60) && believable(lines.tLh, 90)
      && believable(lines.bBase, 80) && believable(lines.bCap, 60) ? lines : null;
    // A time on the Me schedule, in its own line: where its digits are in
    // the line. A talk's has its baseline put on its title's (--me-time-drop,
    // --th-pad in the stylesheet); a session's line is cut to the digits,
    // over its arrow (--me-time-top, --me-time-bot).
    const tl = document.createElement("div");
    tl.style.cssText = "font-size:calc(var(--g-me-time) * var(--fs));line-height:1.15;font-weight:600;";
    const tm = document.createElement("span");
    tm.style.cssText = "display:inline-block;width:0;height:0;vertical-align:baseline;";
    tl.appendChild(tm);
    tl.appendChild(document.createTextNode("12:00"));
    host.appendChild(tl);
    const tlBox = tl.getBoundingClientRect();
    const tBase = tm.getBoundingClientRect().bottom - tlBox.top;
    const tlStyle = getComputedStyle(tl);
    cv.font = "600 200px " + tlStyle.fontFamily;
    const tCap = cv.measureText("0").actualBoundingBoxAscent / 200 * parseFloat(tlStyle.fontSize);
    // (These may be several px either way: not put()'s narrow range.)
    const putPx = (k, n) => {
      if (isFinite(n)) root.style.setProperty(k, (Math.round(n * 100) / 100) + "px");
      else root.style.removeProperty(k);
    };
    putPx("--me-time-drop", capTitle - tBase);
    putPx("--me-time-top", tBase - tCap);
    putPx("--me-time-bot", tlBox.height - tBase);
    // How wide "0:00" is in that type: a session's handle on the Me
    // schedule is made to fit it (--me-time-w4, --me-x in the stylesheet).
    const t4 = document.createElement("span");
    t4.style.cssText = "font-size:calc(var(--g-me-time) * var(--fs));font-weight:600;";
    t4.textContent = "0:00";
    host.appendChild(t4);
    // To a whole screen pixel, so that the bubbles' edges stay sharp.
    const dpr = window.devicePixelRatio || 1;
    const w4 = Math.round(t4.getBoundingClientRect().width * dpr) / dpr;
    const rs = getComputedStyle(root);
    const num = (k, d) => { const n = parseFloat(rs.getPropertyValue(k)); return isFinite(n) ? n : d; };
    ME_TIME_PX = num("--g-me-time", 11) * num("--fs", 1);
    const baseY = num("--g-pad-y", 11) * Math.min(num("--fs", 1), 1) + capTitle;
    if (baseY > 4 && baseY < 80) ME_BASE_Y = baseY;
    document.querySelectorAll(".bubble.timed").forEach(b => {
      b.style.setProperty("--me-g", meGrowPx(b._meGrow) + "px");
    });
    if (w4 > 4 && w4 < 120) {
      root.style.setProperty("--me-time-w4", (Math.round(w4 * 100) / 100) + "px");
      ME_X = Math.max(0, w4 + 2 * num("--g-me-pad", 5) - num("--g-well", 20) * Math.min(num("--fs", 1), 1));
    } else {
      root.style.removeProperty("--me-time-w4");
    }
    // A session's colour bar, as wide as it is drawn (--me-bar).
    const bw = document.createElement("div");
    bw.style.cssText = "border-left:calc(var(--g-sess-bar) * var(--sp)) solid;";
    host.appendChild(bw);
    putPx("--me-bar", parseFloat(getComputedStyle(bw).borderLeftWidth));
  } catch (_) {
    for (const st of styles) { root.style.removeProperty("--trim-" + st[0] + "-top"); root.style.removeProperty("--trim-" + st[0] + "-bot"); }
    for (const k of ["--me-time-w4", "--me-time-drop", "--me-time-top", "--me-time-bot", "--me-bar"]) root.style.removeProperty(k);
  }
  if (host) host.remove();
}
fitTextMetrics();
// What the tuning window asks for. The window and this page talk by messages
// (see the listener below): a page opened from a file is a different origin
// after every reload, so the window could not reach into it for long.
window.__tune = {
  defaults: TUNE_DEFAULTS,
  values: () => tuneValues,
  set(k, n) {
    const v = TUNE_VARS.find(x => x[1] === k);
    if (!v) return;
    if (n === null || !isFinite(n)) n = null;
    else n = Math.min(v[4], Math.max(v[3], n));
    if (n === null || n === TUNE_DEFAULTS[k]) delete tuneValues[k];
    else tuneValues[k] = n;
    saveTune();
  },
  reset() { tuneValues = {}; saveTune(); },
};
window.addEventListener("message", (e) => {
  const m = e.data;
  if (!m || m.conferenceTune !== 1) return;
  // Only this app's own tuning window: it is this page's origin, which for a
  // page opened from a file reads "null".
  if (e.origin !== "null" && e.origin !== location.origin) return;
  if (m.op === "close") { closeTuner(); return; }
  if (m.op === "set") window.__tune.set(String(m.k), m.n === null ? null : Number(m.n));
  else if (m.op === "reset") window.__tune.reset();
  else if (m.op === "theme") setThemeOverride(String(m.v));
  else if (m.op === "clock") tuneSetClock(String(m.mode), String(m.at || ""));
  try {
    e.source.postMessage({ conferenceTuneState: 1, values: tuneValues, test: tuneTestState() }, "*");
  } catch (_) {}
});

/* Light or dark whatever the device says: a testing control (the tuning
   window's buttons). The stylesheets' dark rules are media rules on the
   device's preference. Each has that part of its condition replaced by one
   that always holds (dark) or never does (light), and gets its own back for
   "auto". Kept in memory only: a reload returns to the device's. */
let _themeOverride = "auto";
const THEME_PREF = /\(\s*prefers-color-scheme\s*:\s*dark\s*\)/i;
const _themeRules = new Map();   // media rule -> the condition it came with
function setThemeOverride(mode) {
  if (mode !== "light" && mode !== "dark") mode = "auto";
  _themeOverride = mode;
  const visit = (rules) => {
    for (const r of rules) {
      if (r.media && r.cssRules) {
        const own = _themeRules.has(r) ? _themeRules.get(r) : r.media.mediaText;
        if (THEME_PREF.test(own)) {
          _themeRules.set(r, own);
          r.media.mediaText = mode === "auto" ? own
            : own.replace(THEME_PREF, mode === "dark" ? "(min-width: 0px)" : "(max-width: 0px)");
        }
      }
      if (r.cssRules) visit(r.cssRules);
    }
  };
  for (const sheet of document.styleSheets) {
    let rules = null;
    try { rules = sheet.cssRules; } catch (_) {}
    if (rules) visit(rules);
  }
  // What was drawn in the old colours is drawn again.
  window.dispatchEvent(new Event("resize"));
}

/* The clock the tuning window asks for: "pin" and "fast" at the time in its
   field (as a date-and-time field gives it, YYYY-MM-DDTHH:MM), "real" for the
   real one. A time that cannot be read changes nothing. */
function tuneSetClock(mode, at) {
  if (mode === "real") { clearNowOverride(); return; }
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{1,2}:\d{2})/.exec(at);
  const dir = m ? parseClockDirective("NOW " + m[1] + " " + m[2]) : null;
  if (!dir || Number.isNaN(dir.ms)) return;
  if (mode === "fast") applyFastOverride(dir.ms); else applyNowOverride(dir.ms);
}

/* What the testing controls stand at, for the tuning window to show: the
   look, the clock (with the time in words when it is not the real one) and
   the time its field offers (the clock's own when pinned, and otherwise the
   first session's start). */
function tuneTestState() {
  const two = (n) => String(n).padStart(2, "0");
  const field = (t) => `${t.getFullYear()}-${two(t.getMonth() + 1)}-${two(t.getDate())}`
    + `T${two(t.getHours())}:${two(t.getMinutes())}`;
  let at = "", label = "";
  if (_nowOverride != null) {
    const t = new Date(_nowOverride);
    at = field(t);
    label = `${dateLabelLong(t)}, ${timeLabel(t)}`;
  } else {
    let first = "";
    for (const s of DATA.sessions) if (s.start_ts && (!first || s.start_ts < first)) first = s.start_ts;
    const t = tsToDate(first);
    if (t && !isNaN(t.getTime())) at = field(t);
  }
  return {
    theme: _themeOverride,
    clock: _nowOverride == null ? "real" : (_fastTimer != null ? "fast" : "pinned"),
    at, label,
  };
}

/* Takes the docked panel away, and gives the app the whole screen back. */
function closeTuner() {
  const f = document.getElementById("tuner-frame");
  if (f) f.remove();
  document.body.classList.remove("tuning");
}
function openTuner() {
  // On a phone a window of its own would be another tab, with the page it
  // changes out of sight: there the panel is docked at the top of the
  // screen and the app has the rest below it (see #tuner-frame.top).
  const phone = !isWide() && window.matchMedia("(pointer: coarse)").matches;
  let w = null;
  if (!phone) {
    try { w = window.open("", "conference_tuner", "width=400,height=820"); } catch (_) {}
  }
  if (!w) {
    // No window: dock the panel in this page instead.
    let f = document.getElementById("tuner-frame");
    if (!f) {
      f = el("iframe", { id: "tuner-frame", title: "Graphics tuning" });
      document.body.appendChild(f);
    }
    f.classList.toggle("top", phone);
    document.body.classList.toggle("tuning", phone);
    w = f.contentWindow;
  }
  const doc = w.document;
  doc.open();
  doc.write('<!DOCTYPE html><html><head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width, initial-scale=1">'
    + '<title>Graphics tuning</title></head><body></body></html>');
  doc.close();
  // The panel's code runs in the window itself, not here, so that it outlives
  // a reload of this page. It is handed what it needs to draw itself.
  const init = { vars: TUNE_VARS, defaults: TUNE_DEFAULTS, values: tuneValues, test: tuneTestState() };
  const s = doc.createElement("script");
  s.textContent = "(" + tunerMain.toString() + ")(" + JSON.stringify(init).replace(/</g, "\\u003c") + ");";
  doc.body.appendChild(s);
  try { w.focus(); } catch (_) {}
}

/* The whole of the tuning window. It is run inside that window (openTuner
   passes its source over), so it uses nothing from this page: it is given
   the variables and their values, and sends each change back as a message to
   the window that opened it. */
function tunerMain(init) {
  const d = document;
  const docked = !window.opener && window.parent !== window;
  const host = window.opener || (docked ? window.parent : null);
  const alive = () => !!host && !host.closed;
  const mk = (tag, cls, text) => {
    const e = d.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const st = mk("style");
  st.textContent = [
    "html,body{margin:0;background:#16161a;color:#e9e9ee;font:13px system-ui,-apple-system,Segoe UI,Roboto,sans-serif}",
    "html{-moz-text-size-adjust:none;-webkit-text-size-adjust:100%;text-size-adjust:100%}",
    "body{padding:10px 12px 14px}",
    "h1{font-size:15px;margin:0 0 2px}",
    ".head{position:sticky;top:0;z-index:2;display:flex;align-items:center;justify-content:space-between;background:#16161a;margin:-10px -12px 6px;padding:6px 8px 6px 12px;border-bottom:1px solid #2c2c34}",
    ".head h1{margin:0}",
    ".head button{width:36px;height:36px;padding:0;border-radius:50%;font-size:16px;line-height:1}",
    ".note{color:#9a9aa6;font-size:12px;margin:0 0 8px;line-height:1.35}",
    "h2{font-size:12px;margin:14px 0 4px;color:#ffa37a;font-weight:700}",
    ".row{display:grid;grid-template-columns:1fr 62px 26px;gap:2px 6px;align-items:center;padding:3px 0}",
    ".row label{grid-column:1/4;color:#c9c9d2;font-size:12px}",
    ".row.changed label{color:#ffa37a}",
    ".row .was{color:#8a8a96;font-size:11px}",
    "input[type=range]{width:100%;margin:0;accent-color:#ff8c5c}",
    "input[type=number]{width:100%;box-sizing:border-box;background:#24242b;color:inherit;border:1px solid #3a3a44;border-radius:5px;padding:3px 4px;font:inherit}",
    "button{background:#24242b;color:inherit;border:1px solid #3a3a44;border-radius:5px;padding:4px 9px;font:inherit;cursor:pointer}",
    "button:hover{background:#2e2e37}",
    ".row button{padding:2px 0;visibility:hidden}",
    ".row.changed button{visibility:visible}",
    ".bar{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}",
    ".edge{background:#1f1f25;border-radius:5px;padding:6px 8px;margin:8px 0;font-size:12px;line-height:1.45}",
    ".edge b.off{color:#ff6b81}",
    "textarea{width:100%;box-sizing:border-box;height:120px;background:#101014;color:#d6d6de;border:1px solid #3a3a44;border-radius:5px;font:12px ui-monospace,Consolas,monospace;padding:6px;margin-top:4px}",
    "#gone{display:none;background:#5a1f2a;border-radius:5px;padding:6px 8px;margin:6px 0}",
    ".trow{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:6px 0}",
    ".trow .tlab{color:#c9c9d2;font-size:12px;min-width:70px}",
    ".trow button{padding:6px 10px}",
    "button.on,button.on:hover{background:#ff8c5c;border-color:#ff8c5c;color:#16161a}",
    "input[type=datetime-local]{min-width:0;background:#24242b;color:inherit;border:1px solid #3a3a44;border-radius:5px;padding:4px;font:inherit;color-scheme:dark}",
    ".trow.clock{display:grid;grid-template-columns:70px minmax(0,1fr);justify-items:start}",
    ".trow.clock .tgrp,.trow.clock .tnote{grid-column:2}",
    ".tgrp{display:flex;gap:6px}",
    ".tnote{color:#9a9aa6;font-size:12px}",
    ".tnote:empty{display:none}",
  ].join("");
  d.head.appendChild(st);

  const vars = init.vars, defaults = init.defaults;
  let cur = Object.assign({}, init.values);
  const val = k => (k in cur ? cur[k] : defaults[k]);
  const fmt = n => String(Math.round(n * 1000) / 1000);

  // Docked in the app's page, the title stays in view with a button that
  // closes the panel: the page takes it away (see closeTuner).
  let bClose = null;
  if (docked) {
    const head = mk("div", "head");
    head.appendChild(mk("h1", "", "Graphics tuning"));
    bClose = mk("button", "", String.fromCharCode(10005));
    bClose.title = "Close"; bClose.setAttribute("aria-label", "Close");
    head.appendChild(bClose);
    d.body.appendChild(head);
  } else {
    d.body.appendChild(mk("h1", "", "Graphics tuning"));
  }
  // The testing controls: how the page looks and what time it takes it to
  // be, whatever the device says. A button sends the page what is wanted,
  // and the page's answer says what is now in force (showTest).
  let test = init.test || {};
  let atTouched = false;
  d.body.appendChild(mk("h2", "", "Testing"));
  const trow = (label) => {
    const r = mk("div", "trow");
    r.appendChild(mk("span", "tlab", label));
    d.body.appendChild(r);
    return r;
  };
  const rTheme = trow("Appearance");
  const bTheme = {};
  for (const [k, text] of [["auto", "Device"], ["light", "Light"], ["dark", "Dark"]]) {
    const b = mk("button", "", text);
    b.onclick = () => send({ op: "theme", v: k });
    rTheme.appendChild(b);
    bTheme[k] = b;
  }
  const rClock = trow("Clock");
  rClock.classList.add("clock");
  const at = mk("input"); at.type = "datetime-local";
  at.setAttribute("aria-label", "Time for the clock");
  at.oninput = () => { atTouched = true; };
  rClock.appendChild(at);
  const gClock = mk("div", "tgrp");
  rClock.appendChild(gClock);
  const bClock = {};
  for (const [k, text, tip] of [
    ["pin", "Pin", "Hold the clock at this time"],
    ["fast", "Fast", "Start at this time and run a minute a second"],
    ["real", "Real", "Back to the real clock"]]) {
    const b = mk("button", "", text);
    b.title = tip;
    b.onclick = () => send({ op: "clock", mode: k, at: at.value });
    gClock.appendChild(b);
    bClock[k] = b;
  }
  const clockNote = mk("div", "tnote");
  rClock.appendChild(clockNote);
  function showTest() {
    const theme = test.theme || "auto", clock = test.clock || "real";
    for (const k in bTheme) bTheme[k].classList.toggle("on", k === theme);
    bClock.pin.classList.toggle("on", clock === "pinned");
    bClock.fast.classList.toggle("on", clock === "fast");
    bClock.real.classList.toggle("on", clock === "real");
    // The field offers the page's time until one has been entered here.
    if (!atTouched && test.at && d.activeElement !== at) at.value = test.at;
    clockNote.textContent = clock === "real" ? ""
      : (clock === "fast" ? "Running a minute a second, from " : "Held at ") + (test.label || "") + ".";
  }
  d.body.appendChild(mk("h2", "", "Sliders"));
  d.body.appendChild(mk("p", "note", "Each slider changes the app's page at once. Values stay in this browser until Reset all."));
  const gone = mk("div", "", "The app's page is closed. Open it again and type the code in Find.");
  gone.id = "gone";
  d.body.appendChild(gone);
  const send = (m) => {
    gone.style.display = alive() ? "none" : "block";
    if (!alive()) return;
    m.conferenceTune = 1;
    host.postMessage(m, "*");
  };
  const bar = mk("div", "bar");
  const bReset = mk("button", "", "Reset all");
  const bCopy = mk("button", "", "Copy changes");
  bar.appendChild(bReset); bar.appendChild(bCopy);
  if (bClose) bClose.onclick = () => {
    if (alive()) host.postMessage({ conferenceTune: 1, op: "close" }, "*");
    else if (window.frameElement) window.frameElement.remove();
  };
  d.body.appendChild(bar);
  const edge = mk("div", "edge");
  d.body.appendChild(edge);

  const rows = {};
  let group = null;
  for (const v of vars) {
    if (v[0] !== group) { group = v[0]; d.body.appendChild(mk("h2", "", group)); }
    const k = v[1];
    const row = mk("div", "row");
    const lab = mk("label");
    lab.appendChild(d.createTextNode(v[2] + " "));
    const was = mk("span", "was", "");
    lab.appendChild(was);
    const range = mk("input"); range.type = "range";
    const num = mk("input"); num.type = "number";
    for (const inp of [range, num]) { inp.min = v[3]; inp.max = v[4]; inp.step = v[5]; }
    const back = mk("button", "", String.fromCharCode(8634));
    back.title = "Back to " + fmt(defaults[k]) + v[6];
    row.appendChild(lab); row.appendChild(range); row.appendChild(num); row.appendChild(back);
    d.body.appendChild(row);
    rows[k] = { row, range, num, was, unit: v[6] };
    // Kept in step with what the page does with the same message.
    const push = (n) => {
      if (n !== null && !isFinite(n)) return;
      if (n !== null) n = Math.min(v[4], Math.max(v[3], n));
      if (n === null || n === defaults[k]) delete cur[k]; else cur[k] = n;
      send({ op: "set", k, n });
      refresh();
    };
    range.oninput = () => push(parseFloat(range.value));
    num.oninput = () => { if (num.value !== "") push(parseFloat(num.value)); };
    back.onclick = () => push(null);
  }

  d.body.appendChild(mk("h2", "", "Changes"));
  const out = mk("textarea"); out.readOnly = true;
  d.body.appendChild(out);

  function refresh() {
    const lines = [];
    for (const v of vars) {
      const k = v[1], r = rows[k], n = val(k), changed = k in cur;
      if (d.activeElement !== r.num) r.num.value = fmt(n);
      r.range.value = n;
      r.row.classList.toggle("changed", changed);
      r.was.textContent = changed ? "(was " + fmt(defaults[k]) + r.unit + ")" : "";
      if (changed) lines.push(k + ": " + fmt(n) + r.unit + ";   was " + fmt(defaults[k]) + r.unit + "   (" + v[0] + " - " + v[2] + ")");
    }
    out.value = lines.length ? lines.join("\n") : "Nothing changed.";
    // Where text starts, measured from the session's left edge: the two are
    // meant to be the same.
    const s = val("--g-sess-bar") + val("--g-sess-text");
    const t = val("--g-indent") + val("--g-talk-bar") + val("--g-talk-text");
    edge.textContent = "";
    edge.appendChild(d.createTextNode("Text starts at: session " + fmt(s) + "px, talk under it " + fmt(t) + "px. "));
    edge.appendChild(mk("b", s === t ? "" : "off", s === t ? "Aligned." : "Off by " + fmt(Math.abs(s - t)) + "px."));
    edge.appendChild(mk("br"));
    edge.appendChild(d.createTextNode("Handle ends at " + fmt(val("--g-sess-bar") + val("--g-well")) + "px; a talk's bar ends at " + fmt(val("--g-indent") + val("--g-talk-bar")) + "px."));
  }
  bReset.onclick = () => { cur = {}; send({ op: "reset" }); refresh(); };
  bCopy.onclick = () => {
    out.focus(); out.select();
    try { d.execCommand("copy"); bCopy.textContent = "Copied"; } catch (_) { bCopy.textContent = "Select and copy below"; }
    setTimeout(() => { bCopy.textContent = "Copy changes"; }, 1400);
  };
  // The page answers every message with the values it now has.
  window.addEventListener("message", (e) => {
    if (e.source !== host || !e.data || e.data.conferenceTuneState !== 1) return;
    cur = Object.assign({}, e.data.values || {});
    if (e.data.test) test = e.data.test;
    refresh();
    showTest();
  });
  window.addEventListener("focus", () => send({ op: "hello" }));
  refresh();
  showTest();
}


/* =============================================================== */
/* detail views                                                     */
/* =============================================================== */

/* Build the Session detail header card (the "detail-head" section with
   title, date/time/location meta, tags, presider line, details, and
   the add/remove button). Extracted so both the standalone Session detail
   view and the inline expansion in the Sessions list render an identical
   header. */
/* Append the session's meta rows (date/time/location, tags, presider,
   details) to `container`. Shared by the standalone detail head and the
   in-bubble inline expansion so they stay identical. The session id is
   intentionally not rendered here — it's already the page title in the top
   bar for session-detail views (see pageTitleFor). */
/* The "when" and "where" lines of a detail head: the date and time on one
   line, the location on the next (a link to the map when the map has it).
   Each starts with a small symbol: a clock, a pin.

   The time is a link too: it opens a row under it for delaying the start, to
   cope with a session running behind (a negative number moves it earlier).
   For a session the delay moves the session and all its talks; for a talk it
   moves that talk and the session's later ones (see applyDelays). Once a
   start has been moved, the minutes it moved by follow the time.

   The value is committed on change/Enter — not per keystroke — so applying
   the shift and re-rendering doesn't fight the field for focus. It persists
   (saveState) and travels in the sync payload (see exportState/importState). */
function appendWhereWhen(container, item, loc, isTalk) {
  const sd = tsToDate(item.start_ts);
  if (!sd) return;

  const key = isTalk ? "talkDelays" : "sessionDelays";
  if (!state[key]) state[key] = {};
  const current = state[key][item.id] || 0;
  const what = isTalk
    ? "Delay this talk and the session's later talks by this many minutes"
    : "Delay this session and all its talks by this many minutes";

  const time = el("span", {
    class: "dh-time clickable",
    role: "button",
    tabindex: "0",
    title: "Delay the start",
    "aria-expanded": "false",
  }, `${dateLabelLong(sd)} · ${timeRange(item)}`);
  const symbol = (svg) => el("span", { class: "dh-ic", html: svg, "aria-hidden": "true" });
  const line = el("div", { class: "dh-meta dh-sym" }, [symbol(CLOCK_SVG), time]);
  if (item._shift) {
    line.appendChild(el("span", { class: "dh-shift" },
      ` ${item._shift > 0 ? "+" : "\u2212"}${Math.abs(item._shift)} min`));
  }
  container.appendChild(line);

  const inputId = `delay-${item.id}`;
  const input = el("input", {
    class: "delay-input",
    id: inputId,
    type: "number",
    step: "5",
    inputmode: "numeric",
    placeholder: "0",
    title: what,
  });
  if (current) input.value = String(current);
  const row = el("div", {
    class: "dh-delay",
    hidden: "",
    onclick: (e) => e.stopPropagation(),
  }, [
    el("label", { for: inputId }, isTalk ? "Delay this and later talks by" : "Delay this session by"),
    input,
    el("span", { class: "delay-unit" }, "min"),
  ]);
  container.appendChild(row);
  if (loc) {
    container.appendChild(el("div", { class: "dh-meta dh-sym" },
      [symbol(PIN_SVG), locationNode(loc)]));
  }

  const toggle = (e) => {
    e.stopPropagation();
    row.hidden = !row.hidden;
    time.setAttribute("aria-expanded", row.hidden ? "false" : "true");
    if (!row.hidden) { input.focus(); input.select(); }
  };
  time.addEventListener("click", toggle);
  time.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(e); }
  });

  const commit = () => {
    const n = Math.round(Number(input.value));
    const next = (isFinite(n) && n !== 0) ? n : 0;
    const prev = state[key][item.id] || 0;
    if (next === prev) return;            // nothing changed — leave the view be
    if (next === 0) delete state[key][item.id];
    else state[key][item.id] = next;
    saveState();
    applyDelays();
    // Repaint so the head's time, the talk bubbles, and any other view of
    // these items pick up the shifted times; keep the scroll position.
    rerenderPreservingAnchor();
  };
  input.addEventListener("change", commit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); input.blur(); }
    else if (e.key === "Escape") { e.stopPropagation(); input.value = current ? String(current) : ""; toggle(e); }
  });
}

function appendSessionMetaLines(s, container) {
  // Presider FIRST, so it sits on the line immediately after the title (in
  // both the standalone detail head and the in-bubble inline expansion). The
  // name(s) launch an initials-robust people search; the affiliation launches
  // a plain text search (always the short form when we have one). Each piece
  // is independently tappable.
  //   * multiple presiders -> "Name1 · ShortAff1, Name2 · ShortAff2"
  //   * single presider     -> "Name · ShortAff"  (the original bullet style)
  if (s.presider) {
    const meta = el("div", { class: "dh-meta presider-meta" });
    meta.appendChild(el("strong", {}, "Presider:"));
    meta.appendChild(document.createTextNode(" "));
    const names = s.presider.split(/;|&| and /i)
      .map(p => p.trim()).filter(Boolean);
    // Per-presider short affiliations, aligned to names (NOT de-duped).
    const affList = Array.isArray(s.presider_affs_short)
      ? s.presider_affs_short : [];

    const appendName = (nm) => {
      meta.appendChild(el("span", {
        class: "presider-name clickable",
        title: `Find sessions & talks by ${nm}`,
        onclick: (e) => { e.stopPropagation(); searchFor(nm, "name"); },
      }, nm));
    };
    const appendAff = (affText) => {
      meta.appendChild(el("span", {
        class: "presider-aff clickable",
        title: `Search for “${affText}”`,
        onclick: (e) => { e.stopPropagation(); searchFor(affText, "affil"); },
      }, affText));
    };

    if (names.length > 1) {
      names.forEach((nm, idx) => {
        appendName(nm);
        const affText = (affList[idx] || "").trim();
        if (affText) {
          meta.appendChild(document.createTextNode(" · "));
          appendAff(affText);
        }
        if (idx < names.length - 1) {
          meta.appendChild(el("span", { class: "presider-sep" }, "|"));
        }
      });
    } else {
      appendName(names[0] || s.presider);
      const affDisplay = (s.presider_aff_short
        || (affList[0] || "")
        || s.presider_aff || "").trim();
      if (affDisplay) {
        meta.appendChild(document.createTextNode(" · "));
        appendAff(affDisplay);
      }
    }
    container.appendChild(meta);
  }

  appendWhereWhen(container, s, s.location, false);

  // Tags line. Each tag is an ordered { key, value } pair (e.g.
  // { key: "Format", value: "FS Oral" }), rendered as "Key: Value" and
  // joined with " · ". The session id is NOT shown here — it's already
  // the page title in the top bar for session-detail views (see pageTitleFor).
  const tagText = Array.isArray(s.tags)
    ? s.tags
        .filter(t => t && t.value)
        .map(t => (t.key ? `${t.key}: ${t.value}` : `${t.value}`))
        .join(" · ")
    : "";
  if (tagText) {
    container.appendChild(el("div", { class: "dh-meta" }, tagText));
  }
  // NB: `details` is intentionally NOT shown here. Free-text descriptions can
  // be long (workshop/industry/social blurbs), so they're rendered as a
  // dedicated "Details" section BELOW the head card — see appendSessionDetails,
  // mirroring how a talk's Abstract is presented.
}

/* Render a session's free-text `details` as a "Details" section — a section
   heading plus a body paragraph, exactly like a talk's Abstract. Returns true
   when something was appended. Shared by the standalone session-detail view and
   the Sessions-list inline expansion so both present it identically. Supports
   the same limited inline markup (<sup>/<sub>/<i>/<b>/<em>/<strong>) the
   abstract renderer allows; everything else is escaped. */
function appendSessionDetails(container, s) {
  const d = (s && s.details || "").trim();
  if (!d) return false;
  container.appendChild(el("div", { class: "section-title" }, "Details"));
  const safe = esc(d).replace(/&lt;(\/?(?:sup|sub|i|b|em|strong))&gt;/gi, "<$1>");
  container.appendChild(el("p", { class: "abstract-body", html: safe }));
  return true;
}

function buildSessionHead(s) {
  const added = state.schedule.includes(s.id);
  // data-detail-id lets toggleScheduled find this head's .dh-add button to
  // flip its .added class in lockstep with the schedule state, so a tap on
  // the dh-add button updates without a full re-render.
  const head = el("section", {
    class: `detail-head clr-${s.color}`,
    "data-detail-id": s.id,
    // A tap on the card itself does nothing (Back is in the top bar): the
    // tappable bits inside it are small, and a miss must not leave the page.
    // A hold or a right-click on it opens its circle's menu (see addTargetAt).
  });
  // The session id is NOT shown in the head — it's already the page title
  // in the top bar for session-detail views (see pageTitleFor), so putting
  // it here again was pure duplication.
  head.appendChild(el("h2", { class: "dh-title", html: titleHtml(s.title || "(untitled)") }));
  appendSessionMetaLines(s, head);
  head.appendChild(hiddenTag(s) || document.createTextNode(""));
  head.appendChild(el("button", {
    class: `dh-add${added ? " added" : ""}${!added && wouldConflict(s) ? " clash" : ""}`,
    "aria-label": added ? "Remove from schedule" : "Add to schedule",
    onclick: (e) => { e.stopPropagation(); toggleScheduled(s.id); },
  }));
  return head;
}

function renderSessionDetail(c, sid) {
  const s = sessionMap[sid];
  if (!s) { c.appendChild(el("p", { class: "empty" }, "Session not found.")); return; }

  c.appendChild(buildSessionHead(s));

  // No "Talks" heading and no between-bubble time-headers — the header is
  // followed directly by the talk bubbles, each carrying its start time
  // inline in the chip (the room is implied by the session, so it's omitted).
  const talks = (s.talk_ids || []).map(id => talkMap[id]).filter(Boolean)
                 .sort((a,b) => cmpTs(a.start_ts, b.start_ts));
  if (talks.length) {
    renderTimeGrouped(c, talks, { skipDateHeaders: true, alwaysAll: true, ignoreTypes: true, inlineTime: true });
  }

  // Free-text description (workshop/industry/social blurb) goes UNDER the talk
  // bubbles, in a "Details" section — like a talk's Abstract.
  const hasDetails = appendSessionDetails(c, s);

  // Only say "no talks" when there's genuinely nothing — an event whose content
  // IS its Details blurb shouldn't be labelled empty.
  if (!talks.length && !hasDetails) {
    c.appendChild(el("p", { class: "empty" }, "No talks listed for this session."));
  }
}

/* Sessions list inline expansion: the talk bubbles rendered directly
   beneath an expanded session bubble. The session's extra detail (date,
   tags, presider, details) is shown INSIDE the session bubble itself
   (see makeBubble), so this block holds only the talks — no separate header
   card. Wrapped in a .session-expansion container scoped to one session so
   the indent CSS and the connector drawer can target just this group.

   Returns null when the session has no talks: the bubble already shows the
   full detail, so there's nothing to append — no empty box, no "No talks"
   placeholder, no wasted vertical space. */
function buildSessionExpansion(s) {
  let talks = (s.talk_ids || []).map(id => talkMap[id]).filter(Boolean)
                 .sort((a,b) => cmpTs(a.start_ts, b.start_ts));
  // Unlike session DETAIL (which always lists the full agenda — see
  // renderSessionDetail's alwaysAll), the inline expansion in the Sessions
  // list honors the global Concluded toggle: with it off, hide talks that are
  // past or withdrawn (neither can still be attended), matching how the
  // surrounding list filters its top-level rows. If that leaves nothing, the
  // expansion collapses to null below — the session bubble already carries the
  // full detail, so no empty box is needed.
  if (!state.showPast) {
    talks = talks.filter(t => !isPast(t) && !isWithdrawn(t));
  }
  // Likewise a talk hidden on its own is left out of the expansion.
  talks = talks.filter(t => !isHiddenId(t.id));
  if (talks.length === 0) return null;
  const box = el("div", {
    class: `session-expansion clr-${s.color}`,
    "data-expansion-for": s.id,
  });
  for (const t of talks) {
    box.appendChild(makeBubble(t, { inlineTime: true }));
  }
  return box;
}

function renderTalkDetail(c, tid) {
  const t = talkMap[tid];
  if (!t) { c.appendChild(el("p", { class: "empty" }, "Talk not found.")); return; }
  const s = sessionMap[t.session_id];
  const added = isOnSchedule(t.id);      // in the schedule, or its session is
  const implicit = added && !state.schedule.includes(t.id);

  // data-detail-id lets toggleScheduled find this head's .dh-add button to
  // flip its .added class in lockstep with the schedule state, so a tap on
  // the dh-add button updates without a full re-render.
  const head = el("section", {
    class: `detail-head clr-${t.color}`,
    "data-detail-id": t.id,
    // A tap on the card itself does nothing (Back is in the top bar): the
    // tappable bits inside it are small, and a miss must not leave the page.
    // A hold or a right-click on it opens its circle's menu (see addTargetAt).
  });
  // The talk id is NOT shown here — it's already the page title in the top
  // bar for talk-detail views (see pageTitleFor), so repeating it on a meta
  // row inside the detail head was pure duplication.
  head.appendChild(el("h2", { class: "dh-title", html: titleHtml(displayTitle(t) || "(untitled)") }));
  appendWhereWhen(head, t, effectiveLocation(t), true);
  if (t.status && t.status.toLowerCase() !== "sessioned")
    head.appendChild(el("div", { class: "dh-meta" }, `Status: ${t.status}`));
  head.appendChild(hiddenTag(t) || document.createTextNode(""));
  head.appendChild(el("button", {
    class: `dh-add${added ? " added" : ""}${implicit ? " implicit" : ""}${!added && wouldConflict(t) ? " clash" : ""}`,
    "aria-label": added ? "Remove from schedule" : "Add to schedule",
    onclick: () => toggleOnSchedule(t.id),
  }));
  c.appendChild(head);

  // Authors (one line, with superscript affiliation numbers; speaker
  // bold). Each name is tappable: it launches an initials-robust search
  // for other talks that author co-authored (see searchFor(..,"name")).
  c.appendChild(el("div", { class: "section-title" }, "Authors"));
  const detailAuthors = Array.isArray(t.authors) ? t.authors : [];
  if (detailAuthors.length) {
    const speakerNorm = _norm(t.speaker || "");
    const line = el("p", { class: "author-line" });
    detailAuthors.forEach((a, idx) => {
      const name = (a.name || "").trim();
      // Superscript shows the author's EXPLICIT institution numbers, joined
      // exactly as they're stored (e.g. "1,2").
      const aff  = (Array.isArray(a.insts) ? a.insts : []).join(",");
      const isSpeaker = speakerNorm && _norm(name) === speakerNorm;
      const nameEl = el("span", {
        class: "author-name clickable" + (isSpeaker ? " speaker" : ""),
        title: `Find other talks by ${name}`,
        "data-navkey": "author:" + idx,   // keyboard-nav target (see navItems/navRows)
        onclick: () => searchFor(name, "name"),
      }, name);
      line.appendChild(nameEl);
      if (aff) {
        line.appendChild(el("sup", { class: "aff" }, aff));
      }
      if (idx < detailAuthors.length - 1) {
        line.appendChild(document.createTextNode(", "));
      }
    });
    c.appendChild(line);
  } else if (Array.isArray(t.author_aliases) && t.author_aliases.length) {
    // No structured author list — fall back to the loose alias name forms so
    // each ("A. Descos") is still individually clickable for a co-author search.
    const line = el("p", { class: "author-line" });
    const names = t.author_aliases.map(p => p.trim()).filter(Boolean);
    names.forEach((nm, idx) => {
      const clean = nm.replace(/\*+$/, "").trim();
      line.appendChild(el("span", {
        class: "author-name clickable",
        title: `Find other talks by ${clean}`,
        "data-navkey": "author:" + idx,
        onclick: () => searchFor(clean, "name"),
      }, clean));
      if (idx < names.length - 1) {
        line.appendChild(document.createTextNode(", "));
      }
    });
    c.appendChild(line);
  }

  // Institutions. Each row is clickable: tapping it launches a temporary
  // search for the institution's short form (see searchFor). Rows are
  // numbered by the EXPLICIT number `n` carried on each institution — not by
  // simple 1..N auto-numbering — so the number shown here always matches the
  // superscript that the author line points at, even if numbering is sparse.
  const detailInsts = Array.isArray(t.institutions) ? t.institutions : [];
  if (detailInsts.length) {
    c.appendChild(el("div", { class: "section-title" }, "Institutions"));
    const list = el("ol", { class: "inst-list" });
    const shorts = Array.isArray(t.inst_shorts) ? t.inst_shorts : [];
    detailInsts.forEach((inst, i) => {
      const num       = (inst && inst.n != null) ? String(inst.n) : String(i + 1);
      const longForm  = (inst.name || "").trim();
      const shortForm = (shorts[i] || "").trim();
      // A real <ol> handles numbering + alignment natively; `value` forces the
      // EXPLICIT number `n` (rather than auto 1..N), so the marker still
      // matches the superscript the author line points at even if numbering
      // is sparse or reordered.
      const li = el("li", {
        class: "inst-item" + (shortForm ? " clickable" : ""),
        value: num,
        title: shortForm ? `Search for “${shortForm}”` : "",
      });
      // The affiliation as the program gives it. With a short name it is a
      // link (underlined, see .inst-long) and a keyboard-nav target: a tap
      // anywhere on its row searches for that short name.
      const long = el("span", { class: "inst-long" }, longForm);
      if (shortForm) long.dataset.navkey = "inst:" + i;
      li.appendChild(long);
      if (shortForm) {
        li.addEventListener("click", () => searchFor(shortForm, "affil"));
      }
      list.appendChild(li);
    });
    c.appendChild(list);
  }

  // Abstract (source has literal <sup>/<sub>/<i>/<b> tags — render those,
  // escape everything else for safety).
  if (t.abstract) {
    c.appendChild(el("div", { class: "section-title" }, "Abstract"));
    const safe = esc(t.abstract).replace(
      /&lt;(\/?(?:sup|sub|i|b|em|strong))&gt;/gi, "<$1>");
    c.appendChild(el("p", { class: "abstract-body", html: safe }));
  }

  // Session link
  if (s) {
    c.appendChild(el("div", { class: "section-title" }, "Session"));
    c.appendChild(makeBubble(s));
  }

  appendNotesBox(c, t.id);
}

/* =============================================================== */
/* search                                                           */
/* =============================================================== */

/* Diacritic-insensitive folding, shared by the typed Search tab and the
   click-to-search trips. Folds accented Latin to ASCII so "Bjorn"
   matches "Björn", "Andre" matches "André", etc. NFD handles most of
   it; the map covers single-char extensions that don't decompose. */
const _FOLD_MAP = {
  "ß":"ss","ẞ":"SS","ø":"o","Ø":"O","æ":"ae","Æ":"AE",
  "œ":"oe","Œ":"OE","đ":"d","Đ":"D","ð":"d","Ð":"D",
  "ł":"l","Ł":"L","þ":"th","Þ":"Th",
};
function searchFold(s) {
  return (s || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[ßẞøØæÆœŒđĐðÐłŁþÞ]/g, ch => _FOLD_MAP[ch] || ch)
    .toLowerCase();
}

/* ---- initials-robust author-name matching --------------------------
   A query like "D. Burghoff" (or "D.P. Burghoff", "David Burghoff",
   "Burghoff, D.") should match an author stored in ANY of those forms.
   We model a personal name as: a SURNAME (the last alphabetic token)
   plus a set of GIVEN-name tokens (everything before it). Two names
   match when:
     - their surnames are equal (after folding), AND
     - every given token present in BOTH names is consistent — i.e. one
       is a prefix of the other (so "D" ⊆ "David", "D" ⊆ "D", and a bare
       surname-only query "Burghoff" matches anyone named Burghoff).
   Initials with periods ("D.", "D.P.") split into ["d","p"]; full given
   names stay whole. Comparison is positional only as far as both sides
   supply tokens, which keeps "D. Burghoff" matching "David P. Burghoff"
   while not over-matching unrelated people. */
function _splitGivenTokens(str) {
  // "D.P." -> ["d","p"]; "David" -> ["david"]; "J.-P." -> ["j","p"]
  const out = [];
  for (const chunk of searchFold(str).split(/[\s.\-]+/)) {
    const c = chunk.replace(/[^a-z]/g, "");
    if (c) out.push(c);
  }
  return out;
}
function parsePersonName(raw) {
  // Strip markers like trailing '*', affiliation '=1,2', and any
  // "Surname, Given" inversion -> "Given Surname".
  let s = (raw || "").replace(/\*/g, "").trim();
  const eq = s.indexOf("=");
  if (eq >= 0) s = s.slice(0, eq).trim();
  if (!s) return null;
  if (s.includes(",")) {
    const bits = s.split(",");
    s = (bits.slice(1).join(" ") + " " + bits[0]).trim();
  }
  const toks = s.split(/\s+/).filter(Boolean);
  if (!toks.length) return null;
  // Surname = last token that still has letters after folding.
  let surnameIdx = -1;
  for (let i = toks.length - 1; i >= 0; i--) {
    if (searchFold(toks[i]).replace(/[^a-z]/g, "")) { surnameIdx = i; break; }
  }
  if (surnameIdx < 0) return null;
  const surname = searchFold(toks[surnameIdx]).replace(/[^a-z]/g, "");
  const given = [];
  for (let i = 0; i < surnameIdx; i++) {
    for (const g of _splitGivenTokens(toks[i])) given.push(g);
  }
  return { surname, given };
}
function _givenConsistent(a, b) {
  // Positional comparison up to the shorter token list. A bare-surname
  // side (no given tokens) is treated as a wildcard and always passes.
  //
  // Per position, two tokens are consistent when:
  //   - they are identical, OR
  //   - at least ONE side is a single-letter initial that the other side
  //     begins with (so "l" ⊆ "linran", and "d" ⊆ "david").
  // Crucially, when BOTH sides are full multi-letter given names they must
  // be equal — "linran" and "linsheng" share the prefix "lin" but are
  // different names, so they must NOT match. (Same for Qing vs Qili.)
  if (!a.length || !b.length) return true;
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const x = a[i], y = b[i];
    if (x === y) continue;
    const xInit = x.length === 1;
    const yInit = y.length === 1;
    // Allow an initial to match the other side's first letter, but only
    // when that side either is itself an initial or starts with it.
    if (xInit && y.startsWith(x)) continue;
    if (yInit && x.startsWith(y)) continue;
    return false;
  }
  return true;
}
function personNamesMatch(qName, candName) {
  if (!qName || !candName) return false;
  if (qName.surname !== candName.surname) return false;
  return _givenConsistent(qName.given, candName.given);
}
/* Pull every individual author/presider name a record exposes for
   name-matching. Sources are TIERED so we don't let an initials-only form
   re-introduce ambiguity that the full form already resolved: if a talk
   carries a structured `authors` list (full author names), we match ONLY
   those and ignore the loose alias forms (`author_aliases`).
   Otherwise — e.g. a poster with no detailed entry — we fall back to whatever
   loose forms exist. (Concretely: a "Qili Oz" talk also stores the
   initials "Q. Oz", which would wrongly match a search for "Qing Oz";
   keying off the full author names prevents that.) */
function recordPersonNames(rec) {
  const names = [];
  const push = (s) => { if (s) names.push(s); };
  if (rec.session_id) {
    const authors = Array.isArray(rec.authors) ? rec.authors : [];
    if (authors.length) {
      // Best source: full names. Use these exclusively — do NOT also add the
      // loose alias forms.
      authors.forEach(a => push((a.name || "").trim()));
    } else {
      // No structured full-name list; fall back to the loose alias forms and
      // any single-name fields we have.
      (Array.isArray(rec.author_aliases) ? rec.author_aliases : [])
        .map(p => (p || "").trim()).filter(Boolean).forEach(push);
      push(rec.speaker); push(rec.first_author); push(rec.last_author);
    }
  } else {
    // session: presider field may list multiple, separated by ;, &, or " and "
    (rec.presider || "").split(/;|&| and /i)
      .map(p => p.trim()).filter(Boolean).forEach(push);
  }
  return names;
}
function recordMatchesPersonName(rec, qName) {
  for (const nm of recordPersonNames(rec)) {
    if (personNamesMatch(qName, parsePersonName(nm))) return true;
  }
  return false;
}

/* ---- Search suggestions (affiliation / co-author quick bubbles) ----
   As the user types, we offer up to a few one-tap bubbles below the box
   that jump straight to an exact affiliation or author search — the same
   destinations as the clickable short-affiliation names and author names
   in the detail views. The pools below are the universe of those exact
   targets, deduped and each paired with a folded form for matching.

   Built lazily on first use and memoised: the program is fixed, so the
   set of affiliations and authors never changes during a session. */
let _suggestPools = null;
function suggestPools() {
  if (_suggestPools) return _suggestPools;
  const affMap  = new Map();   // folded -> display (first form wins)
  const nameMap = new Map();
  const addAff = (s) => {
    const disp = (s || "").trim();
    if (!disp) return;
    const f = searchFold(disp);
    if (f && !affMap.has(f)) affMap.set(f, disp);
  };
  const addName = (s) => {
    const disp = (s || "").trim();
    if (!disp) return;
    const f = searchFold(disp);
    if (f && !nameMap.has(f)) nameMap.set(f, disp);
  };
  for (const t of DATA.talks) {
    (Array.isArray(t.inst_shorts) ? t.inst_shorts : []).forEach(addAff);
    addAff(t.speaker_aff);
    addAff(t.last_aff);
    (Array.isArray(t.authors) ? t.authors : []).forEach(a => addName(a && a.name));
  }
  for (const s of DATA.sessions) {
    (Array.isArray(s.presider_affs_short) ? s.presider_affs_short : []).forEach(addAff);
  }
  const toArrAff = (m) => [...m.entries()]
    .map(([fold, disp]) => ({ fold, disp }))
    .sort((a, b) => a.disp.localeCompare(b.disp));
  // Names also carry a parsed {surname, given} so the initials-robust matcher
  // (shared with co-author search) can run without re-parsing each keystroke.
  const toArrName = (m) => [...m.entries()]
    .map(([fold, disp]) => ({ fold, disp, pname: parsePersonName(disp) }))
    .sort((a, b) => a.disp.localeCompare(b.disp));
  _suggestPools = { affs: toArrAff(affMap), names: dropFullerForms(toArrName(nameMap)) };
  return _suggestPools;
}

/* One person is often listed two ways in a program: "Scott Tarnby" on one
   talk and "Scott A. Tarnby" on another. Both would be offered, and both
   lead to the same results, since a name search takes a missing initial as
   unknown. So the fuller form is left out of the names offered when it is
   the plainer one with nothing but initials added after it, and the two
   are listed at a shared affiliation.

   Without the shared affiliation they stay apart: "Scott A. Tarnby"
   somewhere else may well be a different person from "Scott Tarnby". So do
   forms that differ in any other way (an initial against the name it may
   stand for, or a second given name written out), where being the same
   person is a guess. The plainer form has to carry a full given name:
   "S. Tarnby" is not taken to be "S. A. Tarnby". */
function dropFullerForms(names) {
  // Names that could be forms of one another: same surname, same first
  // given name.
  const groups = new Map();
  for (const n of names) {
    const p = n.pname;
    if (!p || !p.surname || !p.given.length) continue;
    const k = p.surname + " " + p.given[0];
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(n);
  }
  const plainerOf = (g, s) => {
    const G = g.pname.given, S = s.pname.given;
    if (G.length >= S.length || !G.some(x => x.length > 1)) return false;
    for (let i = 0; i < G.length; i++) if (G[i] !== S[i]) return false;
    for (let i = G.length; i < S.length; i++) if (S[i].length !== 1) return false;
    return true;
  };
  const pairs = [];                    // [plainer, fuller], affiliations unchecked
  for (const group of groups.values()) {
    if (group.length < 2) continue;
    for (const s of group) for (const g of group) {
      if (g !== s && plainerOf(g, s)) pairs.push([g, s]);
    }
  }
  if (!pairs.length) return names;
  // Where each of those names is listed. Only they are looked up: most
  // names have no other form.
  const affs = new Map();
  for (const [g, s] of pairs) { affs.set(g.fold, new Set()); affs.set(s.fold, new Set()); }
  for (const t of DATA.talks) {
    if (!Array.isArray(t.authors) || !t.authors.some(a => a && affs.has(searchFold((a.name || "").trim())))) continue;
    for (const a of talkAuthorsWithAffs(t)) {
      const at = affs.get(searchFold(a.name));
      if (at) for (const sh of a.affs) at.add(_norm(sh));
    }
  }
  const drop = new Set();
  for (const [g, s] of pairs) {
    const at = affs.get(s.fold);
    for (const sh of affs.get(g.fold)) if (at.has(sh)) { drop.add(s); break; }
  }
  return drop.size ? names.filter(n => !drop.has(n)) : names;
}

/* Surname match for suggestions: equal, OR the typed surname is a prefix of
   the candidate's AND is at least 3 letters. The 3-letter floor is what keeps
   "Velda" → "Veldano" working while stopping a short fragment like "Oz" from
   prefix-matching "Ozley"/"Ozmund" (a bare 2-letter "Oz" still matches a real
   surname "Oz" exactly via the equality branch). */
function _surnameSuggestMatch(qSur, candSur) {
  if (!qSur || !candSur) return false;
  if (qSur === candSur) return true;
  return qSur.length >= 3 && candSur.startsWith(qSur);
}

/* Does a pooled author name satisfy a typed name query? Surname per the rule
   above; given names via the SAME initials-tolerant consistency check the
   co-author search uses (so "Scott Tarnby" hits "Scott A. A. Tarnby",
   "Q. Oz" hits "Qing Oz", but "Qing Oz" never hits "Qili Oz"). */
function _nameSuggestMatch(qName, cand) {
  if (!qName || !cand || !cand.pname) return false;
  if (!_surnameSuggestMatch(qName.surname, cand.pname.surname)) return false;
  return _givenConsistent(qName.given, cand.pname.given);
}

/* "Still-typing the last name" match: a query like "David B" or "Scott Did"
   carries a real given token plus a PARTIAL surname. When the given names are
   consistent, accept a surname that merely STARTS WITH the typed fragment —
   no 3-letter floor here, because the leading given name already anchors the
   match (so "David B" → "David Burghoff" without "B" alone matching everyone).
   Requires at least one given token; a bare partial surname still goes through
   the stricter _surnameSuggestMatch (3+ letters) instead.

   The candidate MUST itself carry given tokens. Without this, a query whose
   "given" name is really an affiliation fragment ("ACME S" parses to given
   "acme" + surname "s") would match a structureless author like "Sorvald ."
   (surname "sorvald", no givens): the empty candidate given list is a
   wildcard, so the bogus "acme" given is never contradicted. Demanding the
   candidate have a given name forces "acme" to actually be checked, which it
   then fails. Legitimate authors ("David Burghoff") always have a given. */
function _namePrefixSuggestMatch(qName, cand) {
  if (!qName || !cand || !cand.pname) return false;
  if (!qName.given.length || !qName.surname) return false;
  if (!cand.pname.given.length) return false;
  const cs = cand.pname.surname;
  if (!cs || !cs.startsWith(qName.surname)) return false;
  return _givenConsistent(qName.given, cand.pname.given);
}

/* Does the folded query q begin a WORD inside the folded candidate string?
   A word boundary is the string start OR any spot right after a non-alphanumeric
   character — so spaces, hyphens, slashes, parens, dots, ampersands all split.
   This is what lets an INTERIOR or HYPHENATED part match: "austin" → "ut austin",
   "cristina" → "ileana-cristina benea-chelmus", while a plain leading prefix
   ("fed" → "federico capasso") is just the i===0 case. */
function _wordPrefixHit(fold, q) {
  if (!fold || !q) return false;
  let i = fold.indexOf(q);
  while (i >= 0) {
    if (i === 0 || !/[a-z0-9]/.test(fold[i - 1])) return true;
    i = fold.indexOf(q, i + 1);
  }
  return false;
}

/* How many sessions+talks a tapped pill would actually return — the SAME
   counts the landing results page computes (affil via _affilHitPredicates,
   name via recordMatchesPersonName). Pills always carry the full canonical
   display string, so the count is stable per (mode, disp) and worth caching;
   it's what we rank the three pills by. */
const _suggestCountCache = new Map();
function _suggestionResultCount(disp, mode) {
  const key = mode + "\u0000" + disp;
  if (_suggestCountCache.has(key)) return _suggestCountCache.get(key);
  let n = 0;
  if (mode === "affil") {
    const { talkHit, sessHit } = _affilHitPredicates(disp);
    for (const s of DATA.sessions) if (sessHit(s)) n++;
    for (const t of DATA.talks) if (talkHit(t)) n++;
  } else {
    const qName = parsePersonName(disp);
    if (qName) {
      for (const s of DATA.sessions) if (recordMatchesPersonName(s, qName)) n++;
      for (const t of DATA.talks) if (recordMatchesPersonName(t, qName)) n++;
    }
  }
  _suggestCountCache.set(key, n);
  return n;
}

/* Find up to 3 exact-target suggestion pills for the search box.

   Nothing fires until 3 characters are typed.

   AFFILIATIONS match when the typed text begins ANY word of the affiliation
   (a word-boundary prefix, splitting on spaces/hyphens/punctuation): "UM " →
   "UM Dearborn"/"UMKC", "Michigan" → "Michigan"/"Michigan State", and an
   interior word like "Austin" → "UT Austin".

   AUTHOR NAMES match through the initials-robust person-name logic shared
   with co-author search: a partial surname ("Velda" → "Veldano"), a name
   missing middle initials ("Scott Tarnby" → "Scott A. A. Tarnby"), or
   given-name initials ("Q. Oz" → "Qing Oz") all hit, while wrong initials
   never do ("Qing Oz" ↛ "Qili Oz"). When the query is a SINGLE word, it ALSO
   matches at the start of any word of a name — interior and hyphenated parts
   included — so "David" → "David Burghoff", "Fed" → "Federico Veldano", and
   "Cristina" → "Ana-Cristina Dorvan-Kelt".

   Candidates are gathered from both passes, then the final list is the THREE
   with the most underlying results, in descending count order (ties keep the
   earlier/alphabetical encounter). */
function suggestionsFor(raw, limit = 3) {
  const q = searchFold((raw || "").trim());
  if (q.length < 3) return [];          // no pills until 3+ chars
  const pools = suggestPools();
  const cand = [];
  const seen = new Set();               // dedupe by mode+folded display
  const add = (disp, mode) => {
    const k = mode + "\u0000" + searchFold(disp);
    if (seen.has(k)) return;
    seen.add(k);
    cand.push({ disp, mode });
  };

  // Affiliation pass: match the typed text at the start of ANY word of the
  // affiliation, not just the whole string — so "austin" surfaces "UT Austin"
  // and "michigan" still surfaces "Michigan"/"Michigan State".
  for (const it of pools.affs) {
    if (_wordPrefixHit(it.fold, q)) add(it.disp, "affil");
  }

  // Author-name pass. Parse the raw query as a person name for the initials-
  // robust structured matching; a single-word query ALSO matches the typed
  // fragment against any word of a name (interior + hyphenated parts).
  const qName = parsePersonName(raw);
  const singleWord = (raw || "").trim().split(/\s+/).filter(Boolean).length === 1;
  const hasGiven = !!(qName && qName.given.length);
  // Structured matching is worth running when there's a usable surname (2+
  // letters) OR a given name anchoring a partial surname ("David B" — surname
  // "b" alone is too short, but the leading "David" makes it safe).
  const runStructured = !!(qName && qName.surname && (qName.surname.length >= 2 || hasGiven));
  if (runStructured || singleWord) {
    for (const it of pools.names) {
      if (runStructured) {
        // Surname (exact / 3+ prefix) + initials match.
        if (_nameSuggestMatch(qName, it)) { add(it.disp, "name"); continue; }
        // Given name + still-typing partial surname ("David B" → David Burghoff).
        if (_namePrefixSuggestMatch(qName, it)) { add(it.disp, "name"); continue; }
      }
      // Single-word query: match the typed fragment at the start of ANY word of
      // the full name — first/middle/last and each hyphenated sub-part. So
      // "cristina" → "Ana-Cristina Dorvan-Kelt", "fed" → "Federico Veldano",
      // "velda" → "Veldano".
      if (singleWord && _wordPrefixHit(it.fold, q)) { add(it.disp, "name"); }
    }
  }

  // Rank by how many results each pill yields, most first; keep top `limit`.
  cand.sort((a, b) =>
    _suggestionResultCount(b.disp, b.mode) - _suggestionResultCount(a.disp, a.mode));
  return cand.slice(0, limit);
}

function renderSuggestions(raw) {
  const wrap = $("#search-suggest");
  if (!wrap) return;
  wrap.innerHTML = "";
  const sugg = suggestionsFor(raw);
  if (!sugg.length) return;
  for (const s of sugg) {
    wrap.appendChild(el("button", {
      type: "button",
      class: "suggest-bubble",
      title: s.mode === "affil"
        ? `Search affiliation “${s.disp}”`
        : `Find sessions & talks by ${s.disp}`,
      onclick: () => searchFor(s.disp, s.mode),
    }, s.disp));
  }
}

/* "Add all" of a search, in the top bar: it acts on every result at once.
   It puts each result onto the schedule in its own right — also a talk that
   is there only through its scheduled session, which then stays when that
   session is taken off. Once every result is on the schedule in its own
   right it reads "Remove all", which takes them all off (a talk of a
   scheduled session is taken out of it, as its own − would). One undo step
   either way. `hits` are the results as rendered; the button keeps them and
   re-reads the schedule whenever it changes (refreshAddAllButtons), so a −
   pressed on one result among them turns it back into "Add all".

   The search that draws the results hands them over with setAddAllHits, and
   the top bar's own redraw (renderTopbarExtras) puts the button in. */
let _addAllHits = null;
function setAddAllHits(hits) {
  _addAllHits = hits && hits.length ? hits : null;
  if ($("#topbar-extra")) renderTopbarExtras(state.activeTab, { view: currentTopView() });
}
function makeAddAllButton(hits) {
  const btn = el("button", { class: "add-all-btn" });
  const allOn = () => hits.every(h => state.schedule.includes(h.id));
  const refresh = () => {
    const all = allOn();
    btn.classList.toggle("added", all);
    btn.textContent = all ? "Remove all" : "Add all";
    const label = all ? `Remove all ${hits.length} results from schedule`
                      : `Add all ${hits.length} results to schedule`;
    btn.setAttribute("aria-label", label);
    btn.title = label;
  };
  btn._refreshAddAll = refresh;
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const removing = allOn();
    beginUndoBatch();
    try {
      withDeferredRefresh(() => {
        for (const h of hits) {
          if (removing) { if (isOnSchedule(h.id)) toggleOnSchedule(h.id); }
          else setScheduleState(h.id, "add");
        }
      });
    } finally {
      endUndoBatch();
    }
    refresh();
  });
  refresh();
  return btn;
}
function refreshAddAllButtons() {
  document.querySelectorAll(".add-all-btn").forEach(b => {
    if (b._refreshAddAll) b._refreshAddAll();
  });
}

function renderSearch(c) {
  const ctrl = el("section", { class: "search-controls" });
  const input = el("input", {
    type: "search",
    id: "search-input",
    placeholder: "Title, authors, affiliation, abstract…",
    autocomplete: "off",
    autocorrect: "off",
    autocapitalize: "off",
    spellcheck: "false",
  });
  input.value = state.searchQuery || "";
  // Debounce the (relatively heavy) suggestion + results recompute so a fast
  // typist triggers it once after they pause rather than on every keystroke.
  // The query itself is stored and saved IMMEDIATELY so nothing is lost if the
  // user navigates away before the timer fires; only the rendering waits.
  let _searchDebounce = null;
  const SEARCH_DEBOUNCE_MS = 300;
  input.addEventListener("input", () => {
    // Not a search: the code that opens the graphics tuning window.
    if (TUNE_CODES.includes(input.value.trim().toLowerCase())) {
      input.value = "";
      openTuner();
    }
    state.searchQuery = input.value;
    saveState();
    clearTimeout(_searchDebounce);
    _searchDebounce = setTimeout(() => {
      renderSuggestions(state.searchQuery);
      // New results for a new query are shown from their start: how far
      // the old results were scrolled says nothing about the new ones.
      setLeftScrollTop(0);
      _winAtTop = true;
      try { rebuildSearchResults(); } finally { _winAtTop = false; }
    }, SEARCH_DEBOUNCE_MS);
  });
  // Select any existing query whenever the field gains focus — tabbing to Find
  // (which auto-focuses), keyboard focus, or a mouse click — so typing replaces
  // the old query in one stroke. For a MOUSE click that brings focus we suppress
  // the default caret placement (which would otherwise collapse the selection)
  // and focus manually; once focused, clicks/drag-select behave normally. Touch
  // is left alone (no preventDefault) so the on-screen keyboard still opens.
  input.addEventListener("focus", () => input.select());
  input.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse" && document.activeElement !== input) {
      e.preventDefault();
      input.focus();
    }
  });
  ctrl.appendChild(input);
  // The add-all circle goes here while the search has results.

  c.appendChild(ctrl);
  // One-tap exact-target bubbles (affiliation / co-author) live just below
  // the input, outside the results container so rebuildSearchResults never
  // clears them.
  c.appendChild(el("div", { id: "search-suggest", class: "search-suggest" }));
  c.appendChild(el("div", { id: "search-results" }));
  renderSuggestions(input.value);
  rebuildSearchResults();
}

/* Pin the app clock to `ms` and refresh everything whose appearance depends
   on "now": the right-hand Me pane (wide screens) and the left list (Now
   group, past/upcoming filtering, today header). Intentionally NOT
   persisted — the override is in-memory only and disappears on reload.

   Note we must NOT call the full render() while the left pane is on Search:
   render() would rebuild the Search view, re-run rebuildSearchResults, see
   the same NOW directive still in the box, and recurse. The Search view
   shows its own confirmation, so it needs no re-render; we refresh the Me
   pane directly, and only full-render when the left pane is on some OTHER
   (time-dependent) view. */
function applyNowOverride(ms) {
  stopFastClock();     // a fresh NOW pin cancels any running FAST run
  _nowOverride = ms;
  refreshForNow();
}

/* Pin the clock to `ms` and then advance it at one minute per real second,
   re-rendering each tick so the "Now" group, past/upcoming filtering and the
   "today" header can be watched evolving. Like NOW, this is in-memory only and
   disappears on reload; typing a NOW (or another FAST) directive replaces it. */
function applyFastOverride(ms) {
  stopFastClock();
  _nowOverride = ms;
  refreshForNow();
  _fastTimer = setInterval(() => {
    _nowOverride += 60000;   // +1 minute of app-time per real second
    refreshForNow();
  }, 1000);
}

function stopFastClock() {
  if (_fastTimer != null) { clearInterval(_fastTimer); _fastTimer = null; }
}

/* Back to the real clock (the tuning window's button). */
function clearNowOverride() {
  stopFastClock();
  _nowOverride = null;
  refreshForNow();
}

/* Shared refresh for a changed `_nowOverride`: the green top-bar clock, the
   wide-screen Me pane, and (unless we're sitting on the Search list, which
   would re-enter this path) the left list/detail. */
function refreshForNow() {
  updateNowClock();
  renderMePane();      // wide-screen right pane; no-op on narrow screens
  drawMeConnectors();
  if (currentTopView() !== "list" || state.activeTab !== "search") {
    render();
  }
}

/* Show or hide the green pinned-clock readout in the top bar to match the
   current override state. Cheap and idempotent — safe to call on every tick
   and after every render. */
function updateNowClock() {
  const elc = $("#now-clock");
  if (!elc) return;
  if (_nowOverride == null) {
    elc.hidden = true;
    elc.textContent = "";
  } else {
    elc.textContent = clockLabel(_nowOverride);
    elc.hidden = false;
  }
}

function rebuildSearchResults() {
  rebuildSearchResultsList();
  winSchedule();   // a windowed list: the rows for where the page stands
  // The lines of the sessions still open in this search (see toggleFindSession).
  if (_findOpen.ids.size) requestAnimationFrame(drawSessionListConnectors);
  // The day and time rows of the new list stick under the search box.
  updateStickyAll();
}
function rebuildSearchResultsList() {
  const wrap = $("#search-results");
  if (!wrap) return;
  if (_wins.content && _wins.content.c === wrap) winDrop("content");   // the windowed list being replaced
  wrap.innerHTML = "";
  // The lines of sessions that were open in the list being replaced.
  { const svg = document.querySelector("#session-list-connectors"); if (svg) svg.remove(); }
  if (_addAllHits) setAddAllHits(null);
  const raw = (state.searchQuery || "").trim();

  // Testing directives: "NOW YYYY-MM-DD HH:MM" pins the app's clock, and
  // "FAST YYYY-MM-DD HH:MM" pins it and then advances it at 1 minute per real
  // second, instead of running a search. Handled before the min-length check
  // so the user gets immediate feedback as they finish typing it.
  const clockDir = parseClockDirective(raw);
  if (clockDir !== null) {
    if (Number.isNaN(clockDir.ms)) {
      wrap.appendChild(el("p", { class: "empty" },
        `Couldn’t read that date. Use ${clockDir.mode} YYYY-MM-DD HH:MM `
        + `(24-hour), e.g. ${clockDir.mode} 2026-05-12 14:30.`));
      return;
    }
    const when = `${dateLabelLong(new Date(clockDir.ms))}, `
               + `${timeLabel(new Date(clockDir.ms))}`;
    const box = el("div", { class: "now-override-note" });
    if (clockDir.mode === "FAST") {
      applyFastOverride(clockDir.ms);
      box.appendChild(el("p", { class: "empty" },
        `Clock started at ${when} and now advances at 1 minute per second. `
        + `Time-based views update live. Reload the page to return to the `
        + `real clock.`));
    } else {
      applyNowOverride(clockDir.ms);
      box.appendChild(el("p", { class: "empty" },
        `Clock pinned to ${when}. Time-based views now behave as if that’s `
        + `the current time. Reload the page to return to the real clock.`));
    }
    wrap.appendChild(box);
    return;
  }

  if (raw.length < 2) {
    wrap.appendChild(el("p", { class: "empty" },
      "Type at least 2 characters to search."));
    return;
  }
  // Diacritic-insensitive search (shared folding + hit predicates).
  // Searching every stored form of a name/affiliation lets a query like
  // "antoine" match a full name even on talks with no structured author entry,
  // while "morvent" still matches the initials-form fields.
  const q = searchFold(raw);
  const { talkHit, sessHit } =
    _textHitPredicates(q);

  // Plain substring matching misses a name when the stored form carries a
  // middle name/initial the query omits: searching "Weng Halvik" can't find
  // the substring inside "Weng W. Halvik". So when the query LOOKS like a
  // person name (a surname plus at least one given token), additionally
  // OR-in the initials-tolerant name matcher, which treats the omitted
  // middle as a wildcard. This only ever ADDS hits to the substring pass.
  const qName = parsePersonName(raw);
  const nameShaped = !!(qName && qName.surname && qName.given.length);
  const talkPred = nameShaped
    ? (t => talkHit(t) || recordMatchesPersonName(t, qName))
    : talkHit;
  const sessPred = nameShaped
    ? (s => sessHit(s) || recordMatchesPersonName(s, qName))
    : sessHit;

  const hits = [
    ...DATA.sessions.filter(sessPred),
    ...DATA.talks.filter(talkPred),
  ].sort((a, b) => cmpTs(a.start_ts, b.start_ts));

  if (hits.length === 0) {
    wrap.appendChild(el("p", { class: "empty" }, `No matches for “${raw}”.`));
    return;
  }
  setAddAllHits(hits);
  // Typed search has no single "mode": the query might be a name, an
  // affiliation, or title text. Expose it as a generic probe so the byline
  // can reveal a hidden author or affiliation when one explains the match.
  _bylineSearchCtx = { mode: "text", query: raw, qName: parsePersonName(raw) };
  try {
    findOpenFor("text:" + raw);
    renderTimeGrouped(wrap, hits, findListOpts());
  } finally {
    _bylineSearchCtx = null;
  }
}

/* Text-search hit predicates, factored out so the temporary click-search
   ("text" mode) matches exactly what the typed Search tab finds. */
function _textHitPredicates(q) {
  const inText = (s) => searchFold(s).includes(q);
  const inArr  = (arr) => Array.isArray(arr) && arr.some(s => inText(s));
  // Author full names + their loose alias forms; institution long names.
  const inAuthors = (t) => (Array.isArray(t.authors) ? t.authors : [])
    .some(a => inText(a.name));
  const inInsts = (t) => (Array.isArray(t.institutions) ? t.institutions : [])
    .some(i => inText(i.name));
  const talkHit = t =>
       inText(t.title) || inAuthors(t) || inArr(t.author_aliases)
    || inInsts(t)
    || inText(t.code)
    || inText(t.speaker) || inText(t.first_author) || inText(t.last_author)
    || inText(t.speaker_aff) || inText(t.last_aff)
    || inArr(t.inst_shorts)
    || inText(t.abstract);   // abstracts are always searched
  const sessHit = s =>
       inText(s.title) || inText(s.code)
    || (Array.isArray(s.tags) && s.tags.some(t => t && (inText(t.value) || inText(t.key))))
    || inText(s.presider) || inText(s.presider_aff)
    || inText(s.presider_aff_short)
    || inText(s.details);   // searchable session description (workshop/etc blurb)
  return { talkHit, sessHit };
}

/* Affiliation matching. An "affil" search is NOT a text search: the query
   is always a canonical short name (the same value rendered on the rows —
   "Caltech", "EPFL", "Polytechnique Montreal"), produced by tapping an
   affiliation. So instead of phrase-matching against text, we ask the
   precise question: does this talk/session carry that exact canonical short
   name? A talk carries it when the name equals one of its canonical
   short-name fields (inst_shorts entries, speaker_aff, or last_aff); a
   session carries it when it equals the presider's canonical short name.

   This is exact set-membership, not substring/phrase matching: "EPFL"
   returns every talk tagged EPFL and nothing else, and a multi-word group
   like "Polytechnique Montreal" matches as a single unit. The whole-word /
   text-bleed gymnastics the old phrase matcher needed (so "MIT" wouldn't
   hit "emitting") are unnecessary here because the canonical short-name
   fields are already the curated identities — there is no free text to
   bleed into. Comparison is diacritic-folded so accent variants unify. */
function _affilHitPredicates(rawQuery) {
  const target = searchFold(rawQuery).trim();
  if (!target) return { talkHit: () => false, sessHit: () => false };

  // Does any entry of a canonical short-name field equal the target? The
  // short-name fields may pack several affiliations separated by
  // ; / | (e.g. multiple presiders); split and compare each entry exactly.
  const nameEquals = (s) => {
    if (!s) return false;
    return searchFold(s).split(/[;/|]+/).some(e => e.trim() === target);
  };
  const nameEqualsArr = (arr) =>
    Array.isArray(arr) && arr.some(nameEquals);

  const talkHit = t =>
       nameEqualsArr(t.inst_shorts)
    || nameEquals(t.speaker_aff)
    || nameEquals(t.last_aff);
  const sessHit = s =>
       nameEquals(s.presider_aff_short)
    || nameEquals(s.presider_aff);
  return { talkHit, sessHit };
}

/* Renders the TEMPORARY click-search results pushed onto the current
   tab's stack (view string "searchresults:<mode>:<query>"). This is the
   landing page when a user taps an author name, an institution, or a
   presider in a detail view. It is intentionally NOT the real Search tab:
   the typed query there is never disturbed, and Back simply pops this
   view to return to the talk/session the user came from. */
/* How Find draws a hit that is a session: as the Sessions list does, with
   the handle that opens its talks under it (a session without talks has the
   handle's strip and no arrow), so that it is not taken for a talk. A talk
   is drawn as it is and indented by the stylesheet.

   What is open here is Find's own, and lasts for one search (_findOpen): the
   sessions left open on the Sessions list, which may be all of them, say
   nothing about a search, and a new search starts with every session shut. */
let _findOpen = { key: null, ids: new Set() };
function findOpenFor(key) {
  if (_findOpen.key !== key) _findOpen = { key, ids: new Set() };
  return _findOpen.ids;
}
function findBubbleOpts(it) {
  if (it.session_id) return null;
  if (!isExpandableSession(it.id)) return { well: true };
  return { expandable: true, expanded: _findOpen.ids.has(it.id),
           onExpand: () => toggleFindSession(it.id) };
}
function findListOpts() {
  return { windowed: true, bubbleOpts: findBubbleOpts, openIds: () => _findOpen.ids };
}

/* Open or close a session in Find's results. The list is drawn again (a
   talk that matched moves under its open session, see renderTimeGrouped),
   with the pressed session kept where it is on the screen. */
function toggleFindSession(id) {
  const open = _findOpen.ids;
  if (!open.has(id) && !isExpandableSession(id)) return;
  const wrap = $("#search-results");
  if (!wrap) return;
  const find = () => [...wrap.querySelectorAll(':scope > .bubble[data-kind="session"]')]
    .find(b => b.getAttribute("data-bubble-id") === id);
  const was = find();
  const top = was ? was.getBoundingClientRect().top : null;
  const y = leftScrollTop();
  if (open.has(id)) open.delete(id); else open.add(id);
  // The old lines go before the rows move (see toggleSessionExpanded).
  const svg = document.querySelector("#session-list-connectors");
  if (svg) svg.remove();

  const v = currentTopView();
  if (v.startsWith("searchresults:")) {
    const payload = v.slice("searchresults:".length), ci = payload.indexOf(":");
    if (_wins.content && _wins.content.c === wrap) winDrop("content");
    wrap.innerHTML = "";
    if (_addAllHits) setAddAllHits(null);
    fillClickSearchResults(wrap, ci < 0 ? "text" : payload.slice(0, ci),
                           ((ci < 0 ? payload : payload.slice(ci + 1)) || "").trim());
  } else {
    rebuildSearchResultsList();
  }
  setLeftScrollTop(y);
  winSync();
  winReveal([id]);
  const now = find();
  if (now && top != null) {
    const d = now.getBoundingClientRect().top - top;
    if (Math.abs(d) > 0.5) { setLeftScrollTop(leftScrollTop() + d); winSync(); }
  }
  applySelection();
  updateStickyAll();
  // The new rows fit their bylines in the next frame; the lines after them.
  requestAnimationFrame(() => {
    drawSessionListConnectors();
    updateStickyAll();
  });
}

function renderClickSearchResults(c, payload) {
  // payload = "<mode>:<query>"
  const ci = payload.indexOf(":");
  const mode  = ci < 0 ? "text" : payload.slice(0, ci);
  const query = ci < 0 ? payload : payload.slice(ci + 1);
  const raw = (query || "").trim();

  // Banner explaining what produced these results, with a Back affordance
  // mirrored in the top bar.
  const KIND_LABEL = {
    name:  "Co-author Search",
    affil: "Affiliation Search",
    text:  "Search",
  };
  const banner = el("div", { class: "click-search-banner" });
  const text = el("span", { class: "csb-text" });
  text.appendChild(el("span", { class: "csb-kind" },
    KIND_LABEL[mode] || "Search"));
  text.appendChild(el("span", { class: "csb-query" }, raw));
  banner.appendChild(text);
  c.appendChild(banner);

  const wrap = el("div", { id: "search-results" });
  c.appendChild(wrap);
  fillClickSearchResults(wrap, mode, raw);
}

/* The results of renderClickSearchResults, into its empty list. On its own
   so that the list alone can be drawn again when a session in it is opened
   or closed (see toggleFindSession). */
function fillClickSearchResults(wrap, mode, raw) {
  if (!raw) {
    wrap.appendChild(el("p", { class: "empty" }, "Nothing to search for."));
    return;
  }

  let talkHit, sessHit;
  if (mode === "name") {
    const qName = parsePersonName(raw);
    if (!qName) {
      wrap.appendChild(el("p", { class: "empty" },
        `Couldn't parse a name from “${raw}”.`));
      return;
    }
    talkHit = t => recordMatchesPersonName(t, qName);
    sessHit = s => recordMatchesPersonName(s, qName);
  } else if (mode === "affil") {
    const preds = _affilHitPredicates(raw);
    talkHit = preds.talkHit;
    sessHit = preds.sessHit;
  } else {
    const preds = _textHitPredicates(searchFold(raw));
    talkHit = preds.talkHit;
    sessHit = preds.sessHit;
  }

  const hits = [
    ...DATA.sessions.filter(sessHit),
    ...DATA.talks.filter(talkHit),
  ].sort((a, b) => cmpTs(a.start_ts, b.start_ts));

  if (hits.length === 0) {
    wrap.appendChild(el("p", { class: "empty" }, `No matches for “${raw}”.`));
    return;
  }
  setAddAllHits(hits);
  _bylineSearchCtx = {
    mode,
    query: raw,
    qName: mode === "name" ? parsePersonName(raw) : null,
  };
  try {
    findOpenFor(mode + ":" + raw);
    renderTimeGrouped(wrap, hits, findListOpts());
  } finally {
    _bylineSearchCtx = null;
  }
}

function renderMe(c) {
  // "Last sync" is a line in the settings below, the same in the one-pane
  // and two-pane Me views.

  const ids = scheduledIds();
  // A scheduled session is one bubble that stands for all its talks. Tapping
  // it opens it up — its talks are then listed too, each in its own time slot
  // and shown as added (they are on the schedule through the session) — and
  // the rest of its row opens the Session detail, as in the Sessions list. A session
  // with a conflict is opened up automatically (see meConflictModel).
  const conflicts = meConflictModel();
  const opened = new Set(state.meExpandedSessions || []);
  const isOpen = (sid) => ids.has(sid) && (opened.has(sid) || conflicts.expanded.has(sid));
  // A talk taken out of its session (isSkipped) is not listed with it.
  const skipped = skippedTalkIds();
  const items = [
    ...DATA.sessions.filter(s => ids.has(s.id)),
    ...DATA.talks   .filter(t => ids.has(t.id)
                                 || (isOpen(t.session_id) && !skipped.has(t.id))),
  ].sort((a, b) => cmpTs(a.start_ts, b.start_ts));

  if (items.length === 0) {
    c.appendChild(el("p", { class: "empty" },
      "Nothing in your schedule. Tap + on any session or talk to add it."));
    // Still show the general conference-notes section, copy button, and
    // attribution below, so notes can be taken even with an empty schedule.
  } else {
    renderTimeGrouped(c, items, {
      ignoreTypes: true,
      ignoreHidden: true,
      // A long schedule is drawn a screenful at a time, like the lists; `me`
      // has its connectors redrawn as rows come and go (winShow).
      windowed: true,
      me: true,
      // A talk-less session (a meal, a reception) has nothing to open: a tap
      // goes straight to its detail. It keeps the handle's strip, without
      // the arrow, so that it looks like the other sessions.
      bubbleOpts: (it) => it.session_id ? null
        : isExpandableSession(it.id)
          ? { expandable: true, expanded: isOpen(it.id),
              onExpand: () => toggleMeSessionExpanded(it.id, conflicts.expanded.has(it.id)) }
          : { well: true },
    });
  }

  // General conference notes — not tied to any session/talk. Stored under the
  // reserved CONFERENCE_NOTES_KEY in state.notes. The "Copy all" control in
  // this section's header exports these PLUS every talk the user has a note on
  // — scheduled or not — and every scheduled session's talks (see
  // doCopyNotes); the post-copy toast confirms the scope.
  appendNotesBox(c, CONFERENCE_NOTES_KEY, {
    title: "Notes",
    placeholder: "General conference notes…",
    tall: true,
    copyAll: true,
  });

  // The settings (below Notes), then About, in this order: the "Conference
  // Settings" heading; the text-size stepper; the buttons that open the
  // venue map, list what is hidden and start the conference over (and the
  // Copy / Share choice, on a device with a share sheet); the "About"
  // heading; the conference (with an OPTIONAL curator credit) and the size
  // of its program; the app name (links to
  // the GitHub repo, styled subtly so it reads as tappable without shouting
  // "link") and the app author; and finally the split-rights note — the app
  // is MIT-licensed (the line links to the license); the program data
  // belongs to the conference and its publishers, not to this project.
  const settings = el("div", { class: "me-settings" });
  // Same style and z-index lift as the Notes heading above it (so it reads
  // identically and stays crisp over the Me-page connector overlay). See
  // .section-title--bright.
  settings.appendChild(el("div", { class: "section-title section-title--bright" },
                          "Conference Settings"));
  const about = el("div", { class: "me-settings me-about" });
  about.appendChild(el("div", { class: "section-title section-title--bright" }, "About"));

  // The conference, first under "About". When DATA.curator carries at least a
  // name, render two lines "<conference> curated by" / "<name, affiliation>";
  // the "<name, affiliation>" text links out when a curator.link is supplied,
  // and is plain (still styled muted) when it isn't. The block always ends
  // with the size of the program, "X sessions, Y talks". With no curator (or
  // no curator name) the block is instead just the conference name over that
  // count, in the same place and style.
  const curator = DATA.curator || null;
  const curatorName = curator && (curator.name || "").trim();
  const confName = (DATA.conference_name || "Conference").trim();
  const countOf = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
  const programSize =
    `${countOf(DATA.sessions.length, "session")}, ${countOf(DATA.talks.length, "talk")}`;
  if (curatorName) {
    const curatorAff = (curator.affiliation || "").trim();
    // "name, affiliation" when an affiliation exists, otherwise just the name.
    const curatorText = curatorAff ? (curatorName + ", " + curatorAff)
                                   : curatorName;
    const curatorLink = (curator.link || "").trim();
    const curatorCredit = curatorLink
      ? el("a", {
          class: "me-attribution-link",
          href: curatorLink,
          target: "_blank",
          rel: "noopener noreferrer",
        }, curatorText)
      : document.createTextNode(curatorText);
    about.appendChild(el("div", { class: "me-curator" }, [
      confName + " curated by",
      el("br"),
      curatorCredit,
      el("br"),
      programSize,
    ]));
  } else {
    about.appendChild(el("div", { class: "me-curator" }, [
      confName,
      el("br"),
      programSize,
    ]));
  }
  // On a device set to another time zone than the conference's, say whose
  // clock the times are on: they are the program's, not converted.
  const realNow = Date.now();
  if (CONF_TZ && confClockMs(realNow) !== realNow) {
    const zoneName = confZoneName(realNow);
    about.lastChild.append(el("br"),
      "Times are the conference's" + (zoneName ? " (" + zoneName + ")" : ""));
  }

  // The buttons, each a symbol: the venue map, when the conference has one,
  // the hidden items, and starting the conference over on this device (which
  // asks first).
  const actionIcon = (inner) =>
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" `
    + `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
  const actionBtn = (label, icon, fn) => el("button", {
    class: "me-action-btn", type: "button",
    title: label, "aria-label": label,
    html: icon,
    onclick: (e) => { e.stopPropagation(); fn(); },
  });
  const actions = el("div", { class: "me-actions" });
  if (MAPS.length) {
    // A folded map.
    actions.appendChild(actionBtn("Venue map",
      actionIcon('<path d="M1.5 6v15.5l6.500-3.500 8 3.500 6.500-3.500V2.500L16 6 8 2.500 1.500 6z"/><path d="M8 2.500V18M16 6v15.500"/>'),
      () => { _mapCam = null; navigate("map:0:"); }));
  }
  // The page that lists what is hidden, and says how to hide.
  actions.appendChild(actionBtn("Hidden talks and sessions", EYE_OFF_SVG,
    () => navigate("hidden")));
  // An arrow turning back on itself.
  actions.appendChild(actionBtn("Reset this conference on this device",
    actionIcon('<path d="M3 4.500v5.500h5.500"/><path d="M5 15.500a8.500 8.500 0 1 0 2-9L3 10"/>'),
    () => confirmResetConference()));
  // The text-size stepper comes first, then the buttons under it, then the
  // synced line with the Copy / Share choice (on a device with a share sheet).
  appendTextSizeControl(settings);
  settings.appendChild(actions);
  // When the schedule was last synced, with the Copy / Share choice beside it.
  appendSyncRow(settings);
  c.appendChild(settings);

  about.appendChild(el("div", { class: "me-attribution" }, [
    el("a", {
      class: "me-attribution-link",
      href: "https://github.com/burghoff/fine_conference_app",
      target: "_blank",
      rel: "noopener noreferrer",
    }, "The Fine Conference App v1.0.1"),
    el("br"),
    el("a", {
      class: "me-attribution-link",
      href: "https://ece.utexas.edu/people/faculty/david-burghoff",
      target: "_blank",
      rel: "noopener noreferrer",
    }, "David Burghoff, UT Austin"),
  ]));

  about.appendChild(el("div", { class: "me-attribution me-rights" }, [
    el("a", {
      class: "me-attribution-link",
      href: "https://github.com/burghoff/fine_conference_app/blob/main/LICENSE",
      target: "_blank",
      rel: "noopener noreferrer",
    }, "App is MIT licensed"),
    el("br"),
    "Data is copyrighted by conference",
    el("br"),
    "and its publishers",
  ]));

  c.appendChild(about);
  updateFontScaleControl();
}

/* Plain-text export of the user's notes. Walks every talk the user has a
   note on — PLUS every scheduled talk (including talks inside scheduled
   sessions) — in chronological order and emits a single-line reference —
   "<number>, <title>, <authors>" — followed by the user's notes underneath.
   The result is plain text with no Markdown, so it pastes cleanly into
   anything.

   Session-level notes are not part of this export — only talk notes
   are. */
function buildNotesText(stats) {
  const ids = scheduledIds();
  const notes = state.notes || {};

  // Gather every talk we should consider: explicitly-scheduled talks
  // PLUS every talk inside a scheduled session. Dedup by id, sort
  // chronologically.
  const talkSet = new Map();   // id -> talk
  for (const t of DATA.talks) {
    if (ids.has(t.id)) talkSet.set(t.id, t);
  }
  for (const s of DATA.sessions) {
    if (!ids.has(s.id)) continue;
    for (const tid of (s.talk_ids || [])) {
      const t = talkMap[tid];
      if (t && !talkSet.has(t.id)) talkSet.set(t.id, t);
    }
  }
  // Also include any talk the user has actually taken a note on, even if it
  // isn't scheduled — "Copy all" means every talk note, not just the ones in
  // the schedule. (Notes are keyed by talk OR the reserved general-notes key;
  // talkMap lookups naturally skip the latter and any session-keyed leftovers.)
  for (const id in notes) {
    if (id === CONFERENCE_NOTES_KEY) continue;
    if (!(notes[id] || "").trim()) continue;
    const t = talkMap[id];
    if (t && !talkSet.has(t.id)) talkSet.set(t.id, t);
  }
  const talks = [...talkSet.values()]
    .sort((a, b) => cmpTs(a.start_ts, b.start_ts));

  const out = [];
  out.push((DATA.conference_name || "Conference") + " — My Notes");
  out.push("=".repeat(60));
  out.push("");

  let anyEmitted = false;
  let talkCount = 0;            // talks whose notes were actually emitted
  let hasGeneral = false;

  // General conference notes (not tied to any session/talk) come first.
  const general = (notes[CONFERENCE_NOTES_KEY] || "").trim();
  if (general) {
    out.push("General notes");
    for (const ln of general.split("\n")) out.push(`  ${ln}`);
    out.push("");                                // blank separator
    anyEmitted = true;
    hasGeneral = true;
  }

  for (const t of talks) {
    const note = (notes[t.id] || "").trim();
    if (!note) continue;                       // skip talks without notes
    out.push(formatTalkReference(t));
    for (const ln of note.split("\n")) out.push(`  ${ln}`);
    out.push("");                              // blank separator
    anyEmitted = true;
    talkCount++;
  }
  if (!anyEmitted) out.push("(No notes yet.)");
  if (stats) { stats.talkCount = talkCount; stats.hasGeneral = hasGeneral; }
  return out.join("\n");
}

/* Build the one-line citation for a talk: "<code>, <title>, <authors>".
   Uses the human-facing `code` (real or synthesized) — not the opaque id.
   Authors are joined with semicolons; the speaker is marked with a
   trailing asterisk when known. Prefers the full names from the structured
   `authors` list; falls back to the loose `author_aliases` form. */
function formatTalkReference(t) {
  const parts = [t.code || t.id || "", displayTitle(t) || "(untitled)"];

  let authorsStr = "";
  const names = (Array.isArray(t.authors) ? t.authors : [])
    .map(a => (a.name || "").trim()).filter(Boolean);
  if (names.length) {
    const speakerKey = (t.speaker || "").replace(/\s+/g, " ").trim().toLowerCase();
    authorsStr = names.map(name => {
      const isSpeaker = speakerKey
        && name.replace(/\s+/g, " ").trim().toLowerCase() === speakerKey;
      return isSpeaker ? `${name}*` : name;
    }).join("; ");
  } else if (Array.isArray(t.author_aliases) && t.author_aliases.length) {
    authorsStr = t.author_aliases.join("; ");
  }
  if (authorsStr) parts.push(authorsStr);

  return parts.join(", ");
}

async function doCopyNotes() {
  const stats = {};
  const text = buildNotesText(stats);
  // Confirmation conveys the SCOPE (this is why the control needn't spell it
  // out): general conference notes + however many talk notes were included.
  const bits = [];
  if (stats.hasGeneral) bits.push("conference notes");
  if (stats.talkCount) bits.push(`${stats.talkCount} talk${stats.talkCount === 1 ? "" : "s"}`);
  const scope = bits.length ? bits.join(" + ") : "no notes yet";
  if (await copyText(text)) {
    flashToast(`Copied: ${scope}.`);
  } else {
    showSyncSheet({
      title: "Copy notes",
      hint:  "Long-press the box below to select all and copy.",
      value: text,
      readOnly: true,
      primaryLabel: "Done",
      onPrimary: () => {},
    });
  }
}

/* ─────────────────────────────────────────────────────────────────
   Me-tab connector tree: when a scheduled session ALSO has scheduled
   talks, draw an L-shaped stroke from the bottom-left of the session
   bubble, down past any intervening items, and right into each child
   talk. Painted as an SVG overlay inside #content (z-index 0) so it
   sits BEHIND bubbles and headers. Lines use the session's category
   color so multiple overlapping groups stay readable; if a group's
   Y-range collides with another already-active group, its vertical
   stroke is shifted a few pixels left so they don't visually merge.

   No-op when the active tab is not "me", when the schedule is empty,
   or when no session+talk pair is both in the schedule.
   ───────────────────────────────────────────────────────────────── */
const SVG_NS = "http://www.w3.org/2000/svg";

/* Stroke width / lateral spacing constants — kept in one place so the
   scoot math below stays in lockstep with the spine spacing. */
const SPINE_W       = 1.5;   // line stroke width, px
/* The spine sits 2 px INSIDE the session bubble's colored left strip
   (which is 4 px wide). The bubble's opaque background paints on top of
   the SVG, so the portion of the spine that's vertically inside the
   bubble disappears — the spine now starts at the bubble's vertical
   MIDDLE and runs down, so it appears to emerge from within the bubble
   (which keeps its rounded corners). It likewise butts against each
   child's strip in the middle when the elbow turns right. */
// SPINE_INSET (how far in from the bar's outer edge the spine runs) is
// declared with the graphics tuning, which sets it from --g-spine.

/* ─────────────────────────────────────────────────────────────────
   Blurred "fade chip" helpers — the connector spine passes BEHIND
   labels (the "TALKS" heading, the time-headers). Rather than relying
   on CSS backdrop-filter on the HTML labels (which renders as a flat
   block — the chip color matches the page so there's nothing to make
   it read as blurred), we paint the chips INSIDE the SVG overlay the
   way a hand-drawn SVG would: a soft-edged, semi-transparent rect the
   color of the page background, with a Gaussian blur applied to the
   RECT ITSELF so its edges feather out. Drawn AFTER the spine path but
   still inside the SVG (which sits behind the HTML), the stack becomes:
   spine (bottom) → blurred page-colored rect (fades the line) → HTML
   label text (top, painted by normal flow). The line dissolves into a
   soft smudge under each label instead of cutting through it.

   ensureBlurDefs(svg) installs a reusable feGaussianBlur filter with a
   generous region so the blur isn't clipped at the rect's edges.
   addFadeChip(svg, rect, bg) paints one chip over a label's box. */
// FADE_BLUR_STD (the gaussian stdDeviation, px) and FADE_OPACITY (the rect's
// opacity: the line shows through softly) are declared with the graphics
// tuning, which sets them from --g-chip-blur and --g-chip-op.

function ensureBlurDefs(svg) {
  if (svg.querySelector("#conn-blur")) return;
  const defs = document.createElementNS(SVG_NS, "defs");
  const filter = document.createElementNS(SVG_NS, "filter");
  filter.setAttribute("id", "conn-blur");
  // Expand the filter region well beyond the rect so the feathered
  // edges aren't cropped (same idea as the example SVG's x/y/width/
  // height overscan on its blur filter).
  filter.setAttribute("x", "-0.5");
  filter.setAttribute("y", "-0.5");
  filter.setAttribute("width", "2");
  filter.setAttribute("height", "2");
  // Blurred in the colours' own space. The default, linear light, has too
  // few steps near black: a dark page colour came back darker at the blur's
  // edge, and the backing showed as a box.
  filter.setAttribute("color-interpolation-filters", "sRGB");
  const blur = document.createElementNS(SVG_NS, "feGaussianBlur");
  blur.setAttribute("stdDeviation", String(FADE_BLUR_STD));
  filter.appendChild(blur);
  defs.appendChild(filter);
  svg.insertBefore(defs, svg.firstChild);
}

/* Paint a single blurred fade chip over `box` ({left,top,width,height}
   in container coords). `bg` is the page background color. A little
   inset padding makes the chip a touch larger than the text so the
   blurred edge fully covers the line under the whole label. */
function addFadeChip(svg, box, bg) {
  const padX = 4, padY = 2;
  const rect = document.createElementNS(SVG_NS, "rect");
  rect.setAttribute("x", String(box.left - padX));
  rect.setAttribute("y", String(box.top - padY));
  rect.setAttribute("width",  String(box.width + padX * 2));
  rect.setAttribute("height", String(box.height + padY * 2));
  rect.setAttribute("rx", "4");
  rect.setAttribute("fill", bg);
  rect.setAttribute("opacity", String(FADE_OPACITY));
  rect.setAttribute("filter", "url(#conn-blur)");
  svg.appendChild(rect);
}

/* Collect container-relative boxes for the labels a connector spine
   passes behind: every .time-header's text chip plus (in session
   detail) the "TALKS" .section-title. Uses the text element's box so
   the chip hugs the label, not the full-width row. */
function fadeChipBoxes(content, rectIn, onlyHeads) {
  const boxes = [];
  const push = (el) => {
    // A time that its session says itself (Me) shows no text to draw behind.
    if (!el || el.closest(".time-header.th-in")) return;
    const r = rectIn(el);
    boxes.push({ left: r.left, top: r.top,
                 width: r.right - r.left, height: r.bottom - r.top });
  };
  // A row that is stuck at the top is measured where it belongs.
  content.classList.add("measuring-headers");
  (onlyHeads || content.querySelectorAll(".time-header .th-text")).forEach(push);
  content.querySelectorAll(".section-title").forEach(push);
  content.classList.remove("measuring-headers");
  return boxes;
}

/* Draw the session→talk connector tree for a Me schedule.

   `container` is the element the schedule was rendered into — normally
   #content (the phone/narrow layout, where Me is a bottom tab) but on
   wide screens it's #me-content (the permanently-affixed right pane).
   Defaulting to #content keeps every existing caller working unchanged.

   We used to gate this on `state.activeTab === "me"`. That's wrong now:
   on wide screens the schedule lives in the right pane regardless of
   which tab the LEFT pane is on. Instead we gate on whether the given
   container is actually showing a Me schedule — which is true when it's
   #me-content (always Me) or when it's #content and the active tab's top
   view is the Me list. */
function drawMeConnectors(container) {
  const content = container || $("#content");
  if (!content) return;
  // Remove any prior overlays first — render() wipes innerHTML so this is
  // usually unnecessary, but it's safe to call repeatedly and protects
  // against resize-handler races.
  content.querySelectorAll("#me-connectors, #me-conflict-connectors")
    .forEach(stale => stale.remove());
  // Also drop any stale scoot styles from a previous draw — every draw
  // computes them fresh.
  content.querySelectorAll(".bubble[data-scoot]").forEach(b => {
    b.style.marginLeft = "";
    b.style.marginRight = "";
    b.removeAttribute("data-scoot");
  });
  // ...and the red conflict rings, likewise set afresh by every draw.
  content.querySelectorAll(".bubble.conflict").forEach(b => b.classList.remove("conflict"));

  // Is this container actually showing a Me schedule right now?
  const showsMeSchedule = (content.id === "me-content")
    || (content.id === "content" && state.activeTab === "me"
        && currentTopView() === "list");
  if (!showsMeSchedule) return;
  if (state.schedule.length === 0) return;

  // The session trees (down the left) and the conflict connectors (down the
  // right) are laid out together; either kind may scoot bubbles sideways.
  drawMeConnectorTree(content);
}

/* Container-relative geometry for the Me overlays, measured via the
   offsetParent chain rather than getBoundingClientRect()-minus-scroll.

   Why: the overlays are position:absolute; top:0/left:0 inside `content`,
   so they live in the container's CONTENT coordinate space (origin at the
   top of the scrollable content, independent of where the container sits
   on screen and independent of scroll). getBoundingClientRect()-based
   math has to subtract the container's on-screen top (cr.top) and add
   scrollTop — but cr.top depends on the chrome above the pane (header +
   the scroll-indicator bar, which appears partway through the render
   pipeline). If the connectors are drawn in a frame where that chrome's
   height differs from the settled value, every coordinate is shifted by
   a constant (the "blur chip sits ~10px above its label" bug, which was
   the 28px indicator bar landing between measurement and paint).
   offsetTop/Left are layout positions relative to the offset parent and
   don't depend on the chrome or scroll at all, so they're stable
   whenever we run. */
function offsetWithin(content, el) {
  let x = 0, y = 0, node = el;
  while (node && node !== content) {
    x += node.offsetLeft;
    y += node.offsetTop;
    node = node.offsetParent;
    if (node && node !== content && !content.contains(node)) break;
  }
  return { x, y };
}
function rectWithin(content, el) {
  const o = offsetWithin(content, el);
  return {
    top:    o.y,
    bottom: o.y + el.offsetHeight,
    left:   o.x,
    right:  o.x + el.offsetWidth,
  };
}

/* Conflicts on the Me schedule: every scheduled item that overlaps another
   gets a red ring (the .conflict class), and the items of each overlap are
   joined by a red connector of the same kind as the session→talk ones — a
   spine down the right with an elbow into each item (drawMeConnectorTree
   draws both kinds). This function only works out the groups.

   What counts as a conflict: two visible scheduled items whose [start, end)
   ranges intersect (abutting items don't). A session whose talks carry the
   timing is never marked itself: when it has a conflict renderMe lists all
   its talks (meConflictModel), and the marks go on the individual talks
   that overlap. A talk never conflicts with the session it belongs to, nor
   with another talk of that same session — those are one commitment, not
   two (the user attends the session and hears its talks). Items without
   both timestamps are ignored.

   One group per overlap, not one per run of overlaps. A group is a set of
   items that are ALL on at one moment — two of them, or more when they
   share a stretch of time — and only the largest such sets count (a set
   inside a bigger one would add nothing). So an item that overlaps two
   others which don't overlap each other is in two groups, one with each,
   whereas a three-way clash is a single group of three. The groups come
   from walking the start and end times in order: whenever an item ends and
   one has begun since the last group was taken, the items on at that
   moment are a group that no other contains.

   Returns the groups, each a list of bubbles in list order. Works from the
   rendered DOM, so hidden past items and the Now bucket are accounted for
   automatically. */
function meConflictGroups(content, rows) {
  // `rows`: every row of a windowed schedule, the undrawn ones as stand-ins
  // (winMeRows); otherwise the bubbles are the ones in the page.
  const bubbles = rows
    ? rows.filter(b => b.classList.contains("added") && b.dataset.bubbleId)
    : [...content.querySelectorAll(".bubble.added[data-bubble-id]")];
  if (bubbles.length < 2) return [];

  const entries = [];
  for (const b of bubbles) {
    const id = b.dataset.bubbleId;
    const item = talkMap[id] || sessionMap[id];
    if (!item || item.start_ts == null || item.end_ts == null) continue;
    if (!item.session_id && sessionTalksCarryTiming(item)) continue;   // its talks stand in
    // ...and the other way round: a session whose talks DON'T carry the
    // timing conflicts as one bubble, so talks listed only through it stay out.
    if (item.session_id && b.classList.contains("implicit")
        && !sessionTalksCarryTiming(sessionMap[item.session_id])) continue;
    const s = tsToDate(item.start_ts), e = tsToDate(item.end_ts);
    if (!s || !e) continue;
    entries.push({
      b,
      family: item.session_id || id,    // a session and its talks: one commitment
      start: s.getTime(), end: e.getTime(),
    });
  }
  if (entries.length < 2) return [];

  // The start and end times, in order. At one instant, items ending there go
  // first (abutting items don't overlap), then items of no length (each on
  // only while something else is under way), then items starting there.
  const events = [];
  entries.forEach((en, i) => {
    if (en.end > en.start) {
      events.push({ t: en.start, rank: 2, i, open: true });
      events.push({ t: en.end,   rank: 0, i, open: false });
    } else {
      events.push({ t: en.start, rank: 1, i, open: true });
      events.push({ t: en.start, rank: 1, i, open: false });
    }
  });
  events.sort((p, q) => (p.t - q.t) || (p.rank - q.rank) || (p.i - q.i)
                        || (p.open ? 0 : 1) - (q.open ? 0 : 1));

  const groups = [];
  const on = new Set();
  let grown = false;      // has anything begun since the last group was taken?
  for (const ev of events) {
    if (ev.open) { on.add(ev.i); grown = true; continue; }
    if (grown) {
      // entries are in list order, and so then is each group
      const members = [...on].sort((p, q) => p - q).map(i => entries[i]);
      // Items of a single commitment being on together is no conflict.
      if (new Set(members.map(m => m.family)).size > 1) {
        groups.push(members.map(m => m.b));
        for (const m of members) m.b.classList.add("conflict");
      }
      grown = false;
    }
    on.delete(ev.i);
  }
  return groups;
}

/* The connector trees of a Me schedule; see drawMeConnectors above for the
   gating and the stale-overlay cleanup that precede it. Two kinds, one down
   each side of the list:

   - session→talk, on the LEFT: a spine in the session's colour that comes
     out of the session bubble's coloured strip and runs down to its last
     scheduled talk, with an elbow turning right into each of those talks;
   - conflict, on the RIGHT: a red spine from the first to the last item of
     a conflict group (meConflictGroups), with an elbow turning left into
     every item of the group.

   A spine never runs behind a bubble: whatever lies alongside a spine is
   scooted away from it (a larger margin on that side, flagged data-scoot)
   until it is clear of it. A conflict's spine is put where that costs the
   least scooting and, among such places, as near its bubbles as it can be;
   when the list's side padding is wide enough, a lone conflict's spine sits
   in the padding and moves nothing. A bubble in several conflicts has their
   elbows stacked one above the other and centred on its middle: conflicts
   that end at this bubble, then those passing it, then those starting at it
   (which keeps a spine arriving from above over one leaving below).

   Each kind is drawn in an overlay of its own, pinned to its side of the
   list and drawn in coordinates counted from that side: the session trees
   in #me-connectors from the left edge, the conflicts in
   #me-conflict-connectors from the right edge. A bubble keeps its distance
   from both edges when the list changes width (the pane's divider being
   dragged, the window being resized), so both kinds stay on their bubbles
   all the while, before the redraw that follows.

   The layout is worked out on the ORDER of the bubbles rather than on
   pixels, because scooting a bubble narrows it and can rewrap its text;
   positions are measured only once every bubble is where it will stay. Each
   side is laid out in its own coordinate — how far a spine or a bubble's
   edge is in from the list's edge on that side — so the two sides share one
   piece of arithmetic: the left side's distances grow rightwards, the right
   side's leftwards. */
function drawMeConnectorTree(content) {
  // A long schedule draws only the rows near the screen (winBuild). The
  // layout below goes by the order of ALL its rows, so that it does not
  // change as rows come and go: the undrawn ones take part as stand-ins.
  // What is measured is measured on the drawn rows, and only the connectors
  // that reach the drawn rows are drawn.
  const live = winLive(content.id);
  const win = live && live.opts.me && live.c === content ? live : null;
  const allBubbles = win ? winMeRows(win) : [...content.querySelectorAll(".bubble")];
  if (allBubbles.length === 0) return;
  const at = new Map(allBubbles.map((b, i) => [b, i]));

  // The groups. A session group has the session bubble as its anchor and its
  // scheduled talks (matched via the data-session-id attribute makeBubble
  // emits) as kids; a conflict group has no anchor, only kids.
  const groups = [];
  const talkBubbles = allBubbles.filter(
    b => b.dataset.kind === "talk" && b.classList.contains("added"));
  const talksOf = new Map();
  for (const tb of talkBubbles) {
    const sid = tb.dataset.sessionId;
    if (!talksOf.has(sid)) talksOf.set(sid, []);
    talksOf.get(sid).push(tb);
  }
  for (const sb of allBubbles) {
    if (sb.dataset.kind !== "session" || !sb.classList.contains("added")) continue;
    const sid = sb.dataset.bubbleId;
    const kids = talksOf.get(sid) || [];
    if (kids.length) groups.push({ anchor: sb, kids });
  }
  for (const kids of meConflictGroups(content, win ? allBubbles : null)) {
    groups.push({ anchor: null, kids });
  }
  if (groups.length === 0) return;

  // Which stretch of the list each group's spine runs alongside.
  for (const g of groups) {
    const idx = g.kids.map(b => at.get(b));
    if (g.anchor) idx.push(at.get(g.anchor));
    g.first = Math.min(...idx);
    g.last  = Math.max(...idx);
    g.members = new Set(g.kids);
  }
  // Top to bottom; of two conflicts starting at one bubble, the longer first:
  // it takes the outer place (the side padding, when there is one) and the
  // shorter then nests inside it, nearer the bubbles.
  groups.sort((p, q) => (p.first - q.first) || (q.last - p.last));
  const sessionGroups  = groups.filter(g => g.anchor);
  const conflictGroups = groups.filter(g => !g.anchor);

  // Container-relative coords in the SVG overlay's space (see offsetWithin
  // for why the offsetParent chain and not getBoundingClientRect()).
  const rectIn = (el) => rectWithin(content, el);
  const svgW = content.clientWidth;

  // Step 1 — where every bubble sits before any scooting (drawMeConnectors
  // has cleared the previous draw's): each edge's distance in from the
  // list's edge on its side, that edge being the outermost margin edge.
  // A windowed schedule is measured the first time it is drawn at a width
  // and text size: after that the layout goes by what was learned then, so
  // that rows coming and going cost no measuring of unscooted bubbles (which
  // makes the browser lay the list out twice over).
  const known = win && win.meBase && win.meBase.key === winKey(content) ? win.meBase : null;
  const rects0 = allBubbles.map(b => (known || b.standIn) ? null : rectIn(b));
  const styles = allBubbles.map(b => (known || b.standIn) ? null : getComputedStyle(b));
  const marginL = styles.map(c => c ? parseFloat(c.marginLeft) || 0 : 0);
  const marginR = styles.map(c => c ? parseFloat(c.marginRight) || 0 : 0);
  const drawnAt = [];
  allBubbles.forEach((b, i) => { if (!b.standIn) drawnAt.push(i); });
  if (!drawnAt.length) return;
  const originL = known ? known.originL
    : Math.min(...drawnAt.map(i => rects0[i].left - marginL[i]));
  const originR = known ? known.originR
    : Math.max(...drawnAt.map(i => rects0[i].right + marginR[i]));
  const baseL = rects0.map(r => r ? r.left - originL : 0);
  const baseR = rects0.map(r => r ? originR - r.right : 0);
  // How much further left a session starts for its time (--me-g).
  const growPx = allBubbles.map(b => meGrowPx(b._meGrow));
  if (win) {
    // Where a bubble starts, and its margins, are the same for every bubble
    // of a kind, but for what a session's time moves it by (growPx): one
    // drawn bubble tells them, and for a kind with none drawn an empty
    // bubble put in for a moment does.
    const like = known ? known.like : {};
    if (!known) {
      for (const i of drawnAt) {
        like[allBubbles[i].dataset.kind] =
          { l: baseL[i] + growPx[i], r: baseR[i], ml: marginL[i] + growPx[i], mr: marginR[i] };
      }
      for (const b of allBubbles) {
        const kind = b.dataset.kind;
        if (like[kind]) continue;
        const probe = el("article", { class: "bubble", "data-kind": kind });
        probe.style.visibility = "hidden";
        allBubbles[drawnAt[0]].after(probe);
        const r = rectIn(probe), cs = getComputedStyle(probe);
        const ml = parseFloat(cs.marginLeft) || 0, mr = parseFloat(cs.marginRight) || 0;
        like[kind] = { l: r.left - originL, r: originR - r.right, ml, mr };
        probe.remove();
      }
      win.meBase = { key: winKey(content), originL, originR, like };
    }
    allBubbles.forEach((b, i) => {
      if (rects0[i]) return;
      const k = like[b.dataset.kind];
      baseL[i] = k.l - growPx[i]; baseR[i] = k.r; marginL[i] = k.ml - growPx[i]; marginR[i] = k.mr;
    });
  }

  // Step 2 — a column for every spine, taken in list order, each side on
  // its own. PUSH_PAST is the clearance a scooted bubble keeps from a spine.
  const PUSH_PAST = 6;
  const ELBOW_GAP = 5;          // between elbows stacked on one bubble, and between conflict spines
  // Does a spine at distance d make bubble i (its edge at edge[i]) keep clear
  // of it? A bubble the spine sends an elbow into always does (PUSH_PAST of
  // room for that elbow); any other bubble only if the spine would cut into it.
  const mustClear = (i, d, members, edge) =>
    members.has(allBubbles[i]) || d > edge[i] - SPINE_W;
  // Edge of bubble i once it is clear of the placed spines alongside it (its
  // own, if it is a session with one, comes out of it instead).
  // (A placed spine is also kept by each bubble it runs alongside, in
  // `beside`, so that a long schedule does not go through every spine for
  // every bubble.)
  const clearOf = (i, placed, edge) => {
    let d = edge[i];
    const alongside = placed.beside[i];
    if (!alongside) return d;
    for (const a of alongside) {
      if (a.anchor === allBubbles[i]) continue;
      if (mustClear(i, a.d, a.members, edge) && a.d + PUSH_PAST > d) d = a.d + PUSH_PAST;
    }
    return d;
  };
  const place = (placed, g) => {
    placed.push(g);
    for (let k = g.first; k <= g.last; k++) (placed.beside[k] || (placed.beside[k] = [])).push(g);
  };

  // Left side: a session's spine comes out of its own bubble, so the bubble
  // is first scooted clear of every spine running past it and the spine
  // follows. The spine runs under the handle's arrow (SPINE_INSET) as long
  // as that moves nothing: talks are already further in than that. When it
  // would run into something it passes (another session), or its session
  // has itself been moved over by a spine, it runs in the bright bar at the
  // bubble's left edge instead (SPINE_INSET_PASSING): whatever a spine
  // passes is moved clear of it, and so is moved over only a little, each
  // further session a little more. (A bubble is moved by whole pixels, so
  // the session's place is rounded here: its spine is then where it will be
  // drawn, and spines side by side are evenly spaced.)
  // A windowed schedule keeps the layout from one draw to the next: it goes
  // by the rows in order and by what was measured once (win.meBase), and
  // neither changes while the same list stands.
  // On Me the handle is wider (--me-x, and growPx for its own time), and its
  // arrow further in by half of that.
  const spineIn = SPINE_INSET + ME_X / 2;
  const moved = [];             // per bubble: how far it is scooted, [left, right]
  const kept = win && win.meLayout && win.meLayout.key === win.meBase.key
    && win.meLayout.groups === groups.length ? win.meLayout : null;
  if (kept) {
    sessionGroups.forEach((g, k) => Object.assign(g, kept.sessions[k]));
    conflictGroups.forEach((g, k) => { g.d = kept.conflicts[k]; });
    for (let i = 0; i < allBubbles.length; i++) moved[i] = kept.moved[i];
  } else {
    const edgeL = baseL.slice();
    const placedL = [];
    placedL.beside = [];
    for (const g of sessionGroups) {
      const i = at.get(g.anchor);
      edgeL[i] = baseL[i] + Math.round(clearOf(i, placedL, baseL) - baseL[i]);
      let passing = edgeL[i] > baseL[i] + 0.5;
      const under = edgeL[i] + spineIn + growPx[i] / 2;
      for (let k = g.first; k <= g.last && !passing; k++) {
        if (k !== i && !g.members.has(allBubbles[k]) && under > baseL[k] - SPINE_W) passing = true;
      }
      g.passing = passing;
      g.inset = passing ? SPINE_INSET_PASSING : spineIn + growPx[i] / 2;
      g.d = edgeL[i] + g.inset;
      place(placedL, g);
    }

    // Right side: a conflict's spine has no bubble to come out of, so it is
    // free to go wherever no spine still running there is in the way. Its
    // columns are ELBOW_GAP apart — side by side, spines are spaced as their
    // elbows are where they stack on one bubble — and are counted inwards
    // from the outermost, which lies PUSH_PAST outside the unscooted bubbles,
    // in the list's side padding. A spine there moves nothing; each column
    // further in takes ELBOW_GAP off the bubbles alongside. (Where the
    // padding is too narrow for that column, they start further in.)
    const column = (k) => k * ELBOW_GAP - PUSH_PAST;
    const outermost = Math.max(0,
      Math.ceil((originR + PUSH_PAST - (svgW - 3)) / ELBOW_GAP - 0.01));
    const placedR = [];
    placedR.beside = [];
    for (const g of conflictGroups) {
      // The spines in the way: those still running where this one starts. One
      // that ENDS at this group's first bubble is not — its elbow there sits
      // above this group's (see the stacking order below) — so conflicts that
      // follow on from one another share a column.
      const running = placedR.filter(a => a.last > g.first);
      const open = (d) => !running.some(a => Math.abs(a.d - d) < ELBOW_GAP - 0.5);
      // How much scooting a spine at d would cause among the bubbles alongside.
      const scooting = (d) => {
        let sum = 0;
        for (let i = g.first; i <= g.last; i++) {
          const now = clearOf(i, placedR, baseR);
          if (mustClear(i, d, g.members, baseR) && d + PUSH_PAST > now) sum += d + PUSH_PAST - now;
        }
        return sum;
      };
      // Columns to try, best first: the innermost one that still leaves the
      // nearest of its bubbles room for an elbow, then those further out, then
      // those further in. The first that causes the least scooting wins.
      let near = Infinity;
      for (const b of g.kids) near = Math.min(near, clearOf(at.get(b), placedR, baseR));
      const hug = Math.max(outermost, Math.floor(near / ELBOW_GAP + 0.01));
      const tries = [];
      for (let k = hug; k >= outermost; k--) tries.push(column(k));
      for (let k = 1; k <= running.length + 2; k++) tries.push(column(hug + k));
      let least = Infinity;
      g.d = tries[tries.length - 1];
      for (const d of tries) {
        if (!open(d)) continue;
        const sc = scooting(d);
        if (sc < least - 0.01) { least = sc; g.d = d; }
      }
      place(placedR, g);
    }

    // Step 3 — scoot. Session bubbles with a spine of their own were settled
    // above; every other bubble now clears the spines alongside it, on each
    // side.
    // A talk keeps as far from the spines in the bar as those are from one
    // another (SPINE_PITCH), whether or not it is one of theirs: with three
    // sessions side by side the innermost spine would otherwise run right by
    // the talks, and only its own talks would move away from it.
    const SPINE_PITCH = Math.round(PUSH_PAST + SPINE_INSET_PASSING);
    const anchors = new Set(sessionGroups.map(g => g.anchor));
    allBubbles.forEach((b, i) => {
      if (!anchors.has(b)) {
        edgeL[i] = clearOf(i, placedL, baseL);
        if (b.dataset.kind === "talk") {
          for (const a of placedL) {
            if (a.passing && i >= a.first && i <= a.last && a.d + SPINE_PITCH > edgeL[i]) edgeL[i] = a.d + SPINE_PITCH;
          }
        }
      }
      const byL = Math.round(edgeL[i] - baseL[i]);
      const byR = Math.round(clearOf(i, placedR, baseR) - baseR[i]);
      moved[i] = [Math.max(0, byL), Math.max(0, byR)];
    });
    if (win) {
      win.meLayout = {
        key: win.meBase.key, groups: groups.length, moved,
        sessions: sessionGroups.map(g => ({ d: g.d, inset: g.inset, passing: g.passing })),
        conflicts: conflictGroups.map(g => g.d),
      };
    }
  }
  allBubbles.forEach((b, i) => {
    const [byL, byR] = moved[i];
    if (byL > 0) b.style.marginLeft  = `${Math.round(marginL[i] + byL)}px`;
    if (byR > 0) b.style.marginRight = `${Math.round(marginR[i] + byR)}px`;
    if (byL > 0 || byR > 0) b.dataset.scoot = "1";
  });

  // Step 4 — measure the settled positions, and give every elbow its
  // height on its bubble. A session's spine is re-read from where its
  // bubble actually landed; a talk has one session, whose elbow comes in
  // under the time beside the talk, on the talk's second line of text. A
  // conflict's spine is where it was placed, in from the right, and its
  // elbows are about the bubble's middle.
  const rects = allBubbles.map(b => b.standIn ? null : rectIn(b));
  // A stand-in's place: its edges as laid out above, at the height its gap
  // gives it.
  const rectAt = (i) => rects[i] || (rects[i] = winStandInRect(win, content, i,
    originL + baseL[i] + moved[i][0], originR - baseR[i] - moved[i][1]));
  // The connectors that are drawn: all of them, or in a windowed schedule
  // those with a row among the drawn ones.
  const reaches = (g) => !win || (g.first < win.hi && g.last >= win.lo);
  const shownSessions  = sessionGroups.filter(reaches);
  const shownConflicts = conflictGroups.filter(reaches);
  const midY = (r) => (r.top + r.bottom) / 2;
  // The height of a session's elbow on talk b (its box r): on the talk's
  // second line of text, midway between that line's baseline and the top of
  // its capitals. That line is the title's second where the title runs to
  // two, and otherwise the line under the title. A talk of one line (and a
  // row that is not drawn) has it halfway from the first line's baseline to
  // the talk's bottom.
  const elbowY = (b, r) => {
    const m = ME_LINES;
    if (m && !b.standIn) {
      const top = b.getBoundingClientRect().top;
      const t = b.querySelector(".bubble-title");
      const tr = t ? t.getBoundingClientRect() : null;
      if (tr && tr.height > 1.5 * m.tLh) return r.top + (tr.top - top) + m.tBase + m.tLh - m.tCap / 2;
      const s = b.querySelector(".bubble-sub");
      const sr = s ? s.getBoundingClientRect() : null;
      if (sr && sr.height > 0) return r.top + (sr.top - top) + m.bBase - m.bCap / 2;
    }
    return (Math.min(r.top + ME_BASE_Y, r.bottom) + r.bottom) / 2;
  };
  for (const g of shownSessions) {
    g.x = rectAt(at.get(g.anchor)).left + g.inset;
    g.ys = new Map(g.kids.map(b => [at.get(b), elbowY(b, rectAt(at.get(b)))]));
  }
  for (const g of conflictGroups) {
    g.x = originR - g.d;
    g.ys = new Map();           // bubble index → height of this group's elbow
  }
  const joins = allBubbles.map(() => []);   // per bubble: conflicts with an elbow into it
  for (const g of shownConflicts) for (const b of g.kids) joins[at.get(b)].push(g);
  const ELBOW_R = 3;            // rounding where a conflict's spine turns into its end elbows
  joins.forEach((list, i) => {
    if (list.length === 0) return;
    // Conflicts ending here, then passing, then starting here. Of two
    // arriving from above the nearer one goes on top, of two leaving below
    // the farther one, so their elbows don't cross a spine.
    const rank = (g) => i === g.last ? 0 : (i === g.first ? 2 : 1);
    list.sort((p, q) => (rank(p) - rank(q)) || (rank(p) === 0 ? q.d - p.d : p.d - q.d));
    const r = rectAt(i);
    // Keep the stack on the straight part of the bubble's right edge.
    const gap = list.length > 1
      ? Math.max(2, Math.min(ELBOW_GAP, (r.bottom - r.top - 16) / (list.length - 1))) : 0;
    list.forEach((g, n) => g.ys.set(i, midY(r) + (n - (list.length - 1) / 2) * gap));
  });

  // Step 5 — build the overlays, one pinned to each side of the list. Each
  // is as tall as the container's full scrollable height (scrollHeight, a
  // layout value independent of scroll, in the same space as
  // offsetWithin()) and `width` wide, with a viewBox that maps its
  // coordinates 1:1: x runs from 0 at the list's left edge in the one
  // pinned left, and from 0 at the list's right edge backwards (so every x
  // in it is negative) in the one pinned right.
  const svgH = content.scrollHeight;
  const newOverlay = (id, width, pinRight) => {
    const s = document.createElementNS(SVG_NS, "svg");
    s.id = id;
    // Force out-of-flow positioning inline, not just via the stylesheet.
    // The overlays are inserted at the start of the container; if one is in
    // normal flow for even a single layout pass (e.g. before its CSS rule
    // is matched, or due to the default inline display of <svg>), it opens
    // a line box at the top of the container and pushes all following
    // content down by ~10px. We measured the label/spine positions BEFORE
    // inserting it, so that shift would leave every spine and fade-chip
    // ~10px above its target. Setting position/display inline guarantees
    // the element is out of flow the instant it exists.
    s.style.position = "absolute";
    s.style.top = "0";
    if (pinRight) s.style.right = "0"; else s.style.left = "0";
    s.style.display = "block";
    s.setAttribute("width",  width);
    s.setAttribute("height", svgH);
    s.setAttribute("viewBox", `${pinRight ? -width : 0} 0 ${width} ${svgH}`);
    // Pin the rendered box to the viewBox size so coordinates map 1:1 and
    // can't be rescaled by any inherited CSS width/height.
    s.style.width  = width + "px";
    s.style.height = svgH + "px";
    return s;
  };
  // The left one spans the list (clientWidth, which excludes a scrollbar):
  // it also carries the fade chips over the labels. The right one is only
  // as wide as the conflict connectors reach in from the right edge.
  const svg = newOverlay("me-connectors", svgW, false);
  const fromRight = (x) => x - svgW;
  let reach = 0;
  for (const g of shownConflicts) {
    for (const i of g.ys.keys()) reach = Math.max(reach, svgW - (rectAt(i).right - 2));
  }
  const conflictSvg = conflictGroups.length
    ? newOverlay("me-conflict-connectors", Math.ceil(reach) + 2, true) : null;
  // A session's colour, for its spine: its bubble's, or for a session that
  // is not drawn that of a drawn session of its colour (an empty one, put in
  // for a moment, if there is none).
  const spineColour = (b) => {
    if (!b.standIn) return getComputedStyle(b).borderLeftColor || "currentColor";
    const cls = "clr-" + b.colour;
    let like = content.querySelector(`.bubble[data-kind="session"].${cssEsc(cls)}`);
    const probe = like ? null
      : el("article", { class: "bubble added has-handle " + cls, "data-kind": "session" });
    if (probe) { probe.style.visibility = "hidden"; allBubbles[drawnAt[0]].after(probe); like = probe; }
    const colour = getComputedStyle(like).borderLeftColor || "currentColor";
    if (probe) probe.remove();
    return colour;
  };

  for (const g of [...shownSessions, ...shownConflicts]) {
    const path = document.createElementNS(SVG_NS, "path");
    const xS = g.anchor ? g.x : fromRight(g.x);

    // The spine. A session's starts at the session bubble's VERTICAL
    // MIDDLE: the bubble's opaque fill paints on top of the SVG, so the
    // segment inside the bubble is hidden and the line appears to emerge
    // from the bubble (which keeps its rounded corners). A conflict's runs
    // from its first elbow to its last.
    //
    // An elbow goes into each kid, ending 2 px inside its edge — the
    // coloured strip on the left, the plain edge on the right (the bubble
    // paints on top, so that end is hidden — the line appears to butt
    // cleanly against the bubble with no gap).
    const parts = [];
    if (g.anchor) {
      const ys = [...g.ys.values(), midY(rectAt(at.get(g.anchor)))];
      parts.push(`M ${xS} ${Math.min(...ys)} L ${xS} ${Math.max(...ys)}`);
      for (const [i, y] of g.ys) parts.push(`M ${xS} ${y} L ${rectAt(i).left + 2} ${y}`);
    } else {
      // The spine and its two end elbows are one stroke with rounded
      // turns, so that where one conflict ends at a bubble and the next
      // starts at it, in the same column, they read as two brackets.
      const ends = [...g.ys].sort((p, q) => p[1] - q[1]);
      const [iTop, yTop] = ends[0], [iBot, yBot] = ends[ends.length - 1];
      const r = Math.min(ELBOW_R, (yBot - yTop) / 2);
      const into = (i) => fromRight(rectAt(i).right - 2);
      parts.push(`M ${into(iTop)} ${yTop} L ${xS - r} ${yTop}`
        + ` Q ${xS} ${yTop} ${xS} ${yTop + r} L ${xS} ${yBot - r}`
        + ` Q ${xS} ${yBot} ${xS - r} ${yBot} L ${into(iBot)} ${yBot}`);
      for (const [i, y] of ends.slice(1, -1)) {
        parts.push(`M ${xS} ${y} L ${into(i)} ${y}`);
      }
    }

    path.setAttribute("d", parts.join(" "));
    path.setAttribute("fill", "none");
    if (g.anchor) {
      path.setAttribute("stroke", spineColour(g.anchor));
    } else {
      path.setAttribute("class", "conflict-tree");
      path.setAttribute("data-conflict-ids", g.kids.map(b => b.dataset.bubbleId).join(" "));
      path.style.stroke = "var(--conflict-line)";
    }
    path.setAttribute("stroke-width", String(SPINE_W));
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    (g.anchor ? svg : conflictSvg).appendChild(path);
  }

  // Fade chips: paint a blurred, page-colored rect over each label the
  // spine passes behind (time-headers here) so the line dissolves under
  // them. Drawn after the paths; HTML labels still paint above the SVG.
  const bg = getComputedStyle(content).getPropertyValue("background-color");
  const pageBg = (bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent")
    ? bg
    : getComputedStyle(document.body).backgroundColor;
  ensureBlurDefs(svg);
  // A windowed schedule has the chips of the time rows around its drawn rows.
  let nearHeads = null;
  if (win) {
    nearHeads = [];
    const k0 = Math.max(0, win.bucketOf[win.lo] - 2);
    const k1 = Math.min(win.buckets.length - 1, win.bucketOf[win.hi - 1] + 2);
    for (let k = k0; k <= k1; k++) {
      const t = win.buckets[k].head.querySelector(".th-text");
      if (t) nearHeads.push(t);
    }
  }
  for (const box of fadeChipBoxes(content, rectIn, nearHeads)) {
    addFadeChip(svg, box, pageBg);
  }

  // Insert at the very start of #content so they paint behind everything
  // else inside this stacking context. (#content is position:relative.)
  // The conflict overlay goes in front of the other in the document — and
  // so beneath its fade chips — which also leaves #me-connectors right
  // before the first date header, as the stylesheet expects.
  content.insertBefore(svg, content.firstChild);
  if (conflictSvg) content.insertBefore(conflictSvg, svg);
}

/* ─────────────────────────────────────────────────────────────────
   Session-detail connector tree: the same L-shaped "elbow" treatment
   the Me schedule uses, applied to a Session detail view. Here the
   parent is the detail-head (the session header card) rather than a
   session bubble, and EVERY talk listed under it is a child — there's
   exactly one group and no sibling sessions, so none of the Me view's
   scoot/overlap machinery is needed. We draw a single vertical spine
   from the head's bottom-left down to the last talk's midpoint, with a
   horizontal elbow turning right into each talk's colored strip.

   The talks are already indented under the head (see the
   body[data-active-view="session-detail"] rule), which leaves a clean
   gutter for the spine + elbows. Painted as an SVG overlay inside
   #content (z-index 0) so it sits BEHIND the head and bubbles, exactly
   like the Me-tab overlay. No-op unless we're actually on a session
   detail view with at least one talk rendered.
   ───────────────────────────────────────────────────────────────── */
function drawSessionDetailConnectors() {
  const content = $("#content");
  if (!content) return;
  // Clear any prior overlay (render() wipes innerHTML, but resize races
  // and repeated calls are possible).
  const stale = content.querySelector("#session-connectors");
  if (stale) stale.remove();

  if (document.body.dataset.activeView !== "session-detail") return;

  const head = content.querySelector(".detail-head");
  if (!head) return;
  const talkBubbles = [...content.querySelectorAll(
    '.bubble[data-kind="talk"]')];
  if (talkBubbles.length === 0) return;

  // Container-relative coords in the SVG overlay's space (same approach
  // as drawMeConnectors). On narrow screens #content scrolls with the
  // window (scrollTop/Left ~0); on wide screens #content is itself the
  // left-pane scroll container, so scrollTop/Left can be non-zero — we
  // include them so the math is correct in both layouts.
  const cr = content.getBoundingClientRect();
  const sx = content.scrollLeft || 0;
  const sy = content.scrollTop  || 0;
  const rectIn = (el) => {
    const r = el.getBoundingClientRect();
    return {
      top:    r.top    - cr.top  + sy,
      bottom: r.bottom - cr.top  + sy,
      left:   r.left   - cr.left + sx,
      right:  r.right  - cr.left + sx,
    };
  };

  const hr = rectIn(head);
  const kids = talkBubbles.map(tb => {
    const r = rectIn(tb);
    return { left: r.left, midY: (r.top + r.bottom) / 2 };
  });

  // Spine X: a little in from the head card's left edge, the card being
  // painted on top of the line's upper end. The card has no handle or arrow,
  // so this is its own distance (--g-spine-detail), not the one the lists use.
  const xS     = hr.left + SPINE_INSET_DETAIL;
  // Start the spine at the header card's VERTICAL MIDDLE rather than its
  // bottom edge. The card's opaque fill paints over the SVG, so the part
  // of the line inside the card is hidden — it appears to run up into the
  // header. Since the line sits behind the card's paint, the rounded
  // bottom-left corner no longer reveals a gap, so we keep it rounded.
  const yStart = (hr.top + hr.bottom) / 2;
  const yEnd   = kids[kids.length - 1].midY;
  const color  = getComputedStyle(head).borderLeftColor || "currentColor";

  const svgW = content.clientWidth;
  const svgH = content.scrollHeight;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.id = "session-connectors";
  svg.setAttribute("width",  svgW);
  svg.setAttribute("height", svgH);
  svg.setAttribute("viewBox", `0 0 ${svgW} ${svgH}`);
  svg.style.width  = svgW + "px";
  svg.style.height = svgH + "px";

  const path = document.createElementNS(SVG_NS, "path");
  const parts = [`M ${xS} ${yStart} L ${xS} ${yEnd}`];
  for (const k of kids) {
    const xC = k.left + 2;   // 2 px into the talk's colored strip
    parts.push(`M ${xS} ${k.midY} L ${xC} ${k.midY}`);
  }
  path.setAttribute("d", parts.join(" "));
  path.setAttribute("fill", "none");
  path.setAttribute("stroke", color);
  path.setAttribute("stroke-width", String(SPINE_W));
  path.setAttribute("stroke-linecap", "round");
  path.setAttribute("stroke-linejoin", "round");
  svg.appendChild(path);

  // Fade chips over the labels the spine passes behind: the time-headers
  // and the "TALKS" section title. Blurred, page-colored rects inside
  // the SVG so the line dissolves softly under each label.
  const bg = getComputedStyle(content).getPropertyValue("background-color");
  const pageBg = (bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent")
    ? bg
    : getComputedStyle(document.body).backgroundColor;
  ensureBlurDefs(svg);
  for (const box of fadeChipBoxes(content, rectIn)) {
    addFadeChip(svg, box, pageBg);
  }

  content.insertBefore(svg, content.firstChild);
}

/* ─────────────────────────────────────────────────────────────────
   Sessions-list inline-expansion connectors: one elbow tree per OPEN
   session. Structurally identical to the session-detail case (one head
   + a contiguous block of child talks, no sibling interleaving), but
   there can be several independent groups down the list — one per
   expanded session — so we iterate the .session-expansion wrappers and
   draw a separate spine for each. No-op unless we're on the Sessions
   list with at least one expanded session that has talks.
   ───────────────────────────────────────────────────────────────── */
function expansionsCanShow() {
  const v = currentTopView();
  return (v === "list" && (state.activeTab === "sessions" || state.activeTab === "search"))
      || v.startsWith("searchresults:");
}
function drawSessionListConnectors() {
  const content = $("#content");
  if (!content) return;
  const stale = content.querySelector("#session-list-connectors");
  if (stale) stale.remove();

  // Only where a session opens in place: the Sessions list and Find's results.
  if (!expansionsCanShow()) return;

  const groups = [...content.querySelectorAll(".session-expansion")];
  if (groups.length === 0) return;

  const cr = content.getBoundingClientRect();
  const sx = content.scrollLeft || 0;
  const sy = content.scrollTop  || 0;
  const rectIn = (el) => {
    const r = el.getBoundingClientRect();
    return {
      top:    r.top    - cr.top  + sy,
      bottom: r.bottom - cr.top  + sy,
      left:   r.left   - cr.left + sx,
      right:  r.right  - cr.left + sx,
    };
  };

  const svgW = content.clientWidth;
  const svgH = content.scrollHeight;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.id = "session-list-connectors";
  svg.setAttribute("width",  svgW);
  svg.setAttribute("height", svgH);
  svg.setAttribute("viewBox", `0 0 ${svgW} ${svgH}`);
  svg.style.width  = svgW + "px";
  svg.style.height = svgH + "px";

  // Map session id -> its bubble once, so we don't build dynamic selectors
  // (session ids can contain characters that need CSS escaping).
  const sessionBubbleById = {};
  for (const b of content.querySelectorAll('.bubble[data-kind="session"]')) {
    sessionBubbleById[b.getAttribute("data-bubble-id")] = b;
  }

  for (const box of groups) {
    // The spine's parent is the session BUBBLE that this expansion belongs
    // to (the bubble now holds the detail; the expansion holds only talks).
    const sid = box.getAttribute("data-expansion-for");
    const sBubble = sessionBubbleById[sid];
    if (!sBubble) continue;
    const talkBubbles = [...box.querySelectorAll('.bubble[data-kind="talk"]')];
    if (talkBubbles.length === 0) continue;

    const hr = rectIn(sBubble);
    const kids = talkBubbles.map(tb => {
      const r = rectIn(tb);
      return { left: r.left, midY: (r.top + r.bottom) / 2 };
    });
    const xS     = hr.left + SPINE_INSET;
    // Start the spine high inside the session bubble (near its top third) and
    // also run a horizontal stub rightward to the bubble's horizontal midpoint.
    // The bubble's fill is opaque and paints over the SVG, so this whole
    // upper portion is hidden — but anchoring the line DEEP inside the bubble
    // means that when the bubble briefly scales down on :active press (and its
    // bottom edge lifts a hair), there's no spine tail exposed in the gap: the
    // visible part of the line still starts below the (shrunk) bubble with the
    // anchor safely buried. Without this, the spine began at the bubble's
    // vertical middle and its lower stretch peeked out during the press.
    const yTop   = hr.top + (hr.bottom - hr.top) * 0.33;
    const xMid   = (hr.left + hr.right) / 2;
    const yEnd   = kids[kids.length - 1].midY;
    const color  = getComputedStyle(sBubble).borderLeftColor || "currentColor";

    const path = document.createElementNS(SVG_NS, "path");
    // Horizontal stub under the bubble (spine -> bubble midpoint), then the
    // vertical spine from that anchor down to the last talk, then the elbows.
    const parts = [
      `M ${xS} ${yTop} L ${xMid} ${yTop}`,
      `M ${xS} ${yTop} L ${xS} ${yEnd}`,
    ];
    for (const k of kids) {
      const xC = k.left + 2;   // 2 px into the talk's colored strip
      parts.push(`M ${xS} ${k.midY} L ${xC} ${k.midY}`);
    }
    path.setAttribute("d", parts.join(" "));
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", color);
    path.setAttribute("stroke-width", String(SPINE_W));
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    svg.appendChild(path);
  }

  // No fade chips needed: there are no time-headers or section titles
  // inside an expansion for the spine to cross.
  content.insertBefore(svg, content.firstChild);
}

/* Window resize → bubble layouts may shift, so the SVG paths need to
   rebuild. Debounced. Covers the Me schedule's connector tree, the
   session-detail elbows, and the Sessions-list inline-expansion elbows. */
let _meResizeTimer = null;
window.addEventListener("resize", () => {
  if (_meResizeTimer) clearTimeout(_meResizeTimer);
  _meResizeTimer = setTimeout(() => {
    _meResizeTimer = null;
    // Narrow layout: Me lives in #content; redraw there when it's active.
    if (state.activeTab === "me") drawMeConnectors();
    // Wide layout: the schedule lives in the right pane regardless of the
    // left tab, so redraw its connectors against #me-content.
    if (isWide()) { const p = $("#me-content"); if (p) drawMeConnectors(p); }
    if (document.body.dataset.activeView === "session-detail")
      drawSessionDetailConnectors();
    if (expansionsCanShow())
      drawSessionListConnectors();
    // Bubble width changed (e.g. orientation flip): re-evaluate author-name
    // abbreviation so bylines neither over-truncate nor needlessly stay
    // abbreviated at the new width.
    refitAllBylines();
  }, 120);
});

/* Human-readable "Last sync" formatter:
   - never synced            → "never"
   - <60 s ago               → "just now"
   - <60 m ago               → "5 minutes ago"
   - same calendar day       → "today, 2:34 PM"
   - same calendar yesterday → "yesterday, 2:34 PM"
   - older                   → "Tue · May 19, 2:34 PM" */
/* Compact sync label for the Me chrome. Returns the COMPLETE text (including
   the "Synced" verb) or "" when there's been no sync yet — callers render it
   verbatim with no prefix, so the header stays empty until the first sync.
   Units are abbreviated (m/h) for tight chrome; once past a day we show a
   short date instead of an ever-growing "Nd ago". */
function formatLastSync(ts) {
  if (!ts) return "";
  const d   = new Date(ts);
  const now = new Date();
  const diff = (now - d) / 1000;
  if (diff < 60)   return "Synced just now";
  if (diff < 3600) return `Synced ${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `Synced ${Math.floor(diff / 3600)}h ago`;
  const yest = new Date(now); yest.setDate(yest.getDate() - 1);
  if (d.toDateString() === yest.toDateString()) {
    return `Synced yesterday, ${timeLabel(d)}`;
  }
  return `Synced ${dateLabelLong(d)}`;
}

/* =============================================================== */
/* topbar extras (Copy/Paste on Me)                                 */
/* =============================================================== */

/* The stroked double-chevron icon shared by every expand/collapse control
   (the top bar's all-sessions toggle and each time header's per-bucket toggle).
   dir "down" = chevrons point down = "open below"; "up" = "close up". */
function chevronsSvg(dir, centred) {
  // The pair leans the way it points: "down" sits low in its box, "up" high.
  // `centred` draws it in the middle of the box instead, for the top bar,
  // where it stands beside the title.
  const paths = centred
    ? (dir === "up"
      ? '<path d="M5 11.75 12 6.25l7 5.5"></path><path d="M5 17.75 12 12.25l7 5.5"></path>'
      : '<path d="M5 6.25 12 11.75l7-5.5"></path><path d="M5 12.25 12 17.75l7-5.5"></path>')
    : dir === "up"
    ? '<path d="M5 9.5 12 4l7 5.5"></path><path d="M5 15.5 12 10l7 5.5"></path>'
    : '<path d="M5 8.5 12 14l7-5.5"></path><path d="M5 14.5 12 20l7-5.5"></path>';
  return '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
       + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
       + 'stroke-linejoin="round" aria-hidden="true">' + paths + '</svg>';
}

/* Lined "document with corner fold" icon shown next to Back on talk-detail
   pages in the _papers build when the talk has an embedded paper to open.
   Same stroke conventions as chevronsSvg above so the corner reads as one
   visual family. */
function docIconSvg() {
  return '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
       + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
       + 'stroke-linejoin="round" aria-hidden="true">'
       + '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/>'
       + '<polyline points="14 3 14 9 20 9"/>'
       + '<line x1="8" y1="13" x2="16" y2="13"/>'
       + '<line x1="8" y1="17" x2="14" y2="17"/></svg>';
}

/* Return a Blob URL for the talk's embedded paper, building it on first
   use and caching it on window.__paperUrls so middle-click and same-tab
   navigation share the same URL (the browser would otherwise re-render
   the same PDF under two different URLs). The paper bytes live in an inert
   <script type="text/fca-paper" id="fca-paper-<id>"> element at the end of the
   body (so they don't block first paint and are never parsed as one giant JS
   literal); we read and decode just this talk's element on demand. Returns null
   in the lightweight build (no such element) or when this talk has no paper. */
function paperUrlFor(id) {
  if (typeof document === "undefined") return null;
  const el = document.getElementById("fca-paper-" + id);
  if (!el) return null;
  if (!window.__paperUrls) window.__paperUrls = {};
  if (window.__paperUrls[id]) return window.__paperUrls[id];
  const b64 = (el.textContent || "").trim();
  if (!b64) return null;
  // atob -> binary string -> Uint8Array (the only byte-array shape Blob
  // accepts in older mobile browsers without ArrayBuffer transfer).
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const blob = new Blob([bytes], { type: el.getAttribute("data-mime") || "application/pdf" });
  const url = URL.createObjectURL(blob);
  window.__paperUrls[id] = url;
  return url;
}

/* A raw PDF blob opens with a generic browser icon and a blob:-URL "title".
   This wraps it in a tiny HTML page that embeds the PDF and links the SAME
   favicon the app uses (read straight off our own <link rel="icon">), plus a
   readable <title> (the paper's code + title) — so the paper's own browser TAB
   carries the app icon and a real name. Returns a cached blob: URL, or null when
   there's no paper. Used only on the desktop (fine-pointer) path; touch devices
   open the raw PDF instead, since iOS Safari won't render an embedded PDF. */
function paperViewerUrlFor(id) {
  const pdfUrl = paperUrlFor(id);
  if (!pdfUrl) return null;
  if (!window.__paperViewerUrls) window.__paperViewerUrls = {};
  if (window.__paperViewerUrls[id]) return window.__paperViewerUrls[id];
  const t = talkMap[id];
  const code = (t && (t.code || t.id)) || "Paper";
  const name = (t && displayTitle(t)) || "";
  const titleText = name ? `${code} · ${name}` : code;
  const iconLink = document.querySelector('link[rel="icon"]');
  const iconTag = iconLink
    ? `<link rel="icon" type="image/svg+xml" href="${esc(iconLink.getAttribute("href") || "")}">`
    : "";
  const doc = '<!doctype html><html><head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width, initial-scale=1">'
    + `<title>${esc(titleText)}</title>${iconTag}`
    + "<style>html,body{margin:0;height:100%}"
    + "embed{width:100%;height:100vh;border:0}</style></head>"
    + `<body><embed type="application/pdf" src="${esc(pdfUrl)}"></body></html>`;
  const url = URL.createObjectURL(new Blob([doc], { type: "text/html" }));
  window.__paperViewerUrls[id] = url;
  return url;
}

function renderTopbarExtras(tab, top) {
  const slot = $("#topbar-extra");
  slot.innerHTML = "";
  // Items selected by a hold (see pickStart), or several with the keyboard
  // (see pickShown): the title gives way to an x and their number, which
  // lets them go, and the corner to their menu.
  _pickDrawn = "";
  const pk = $("#topbar-pick");
  if (pk) pk.innerHTML = "";
  const shown = pickShown();
  document.body.classList.toggle("picking", shown);
  if (shown) {
    const n = pickIds().length;
    _pickDrawn = String(n);
    (pk || slot).appendChild(el("button", {
      class: "icon-btn pick-x",
      title: "Clear the selection",
      "aria-label": `${n} selected. Clear the selection`,
      onclick: () => clearSelection(),
    }, [el("span", { html: X_SVG, style: "display:inline-flex" }),
        el("span", { class: "pick-n" }, `${n} selected`)]));
    slot.appendChild(el("button", {
      class: "icon-btn over-plus pick-dots",
      title: "Selected items",
      "aria-label": "What to do with the selected items",
      html: DOTS_SVG,
      onclick: (e) => openPickMenu(e.currentTarget),
    }));
    return;
  }
  // A search with results: "Add all" / "Remove all" (setAddAllHits).
  if (_addAllHits && tab === "search"
      && (top.view === "list" || String(top.view).startsWith("searchresults:"))) {
    slot.appendChild(makeAddAllButton(_addAllHits));
  }
  const left = $("#topbar-left");
  if (left) left.innerHTML = "";
  // Talk detail in the _papers build: surface the embedded paper via a
  // doc-icon anchor next to Back. Skipped silently when no paper exists
  // for this talk, or in the lightweight build (no window.PAPERS).
  //
  // Desktop (fine pointer): a plain <a href> opens the paper in the SAME
  // tab, and the browser's native middle-click / ctrl/cmd-click open it
  // in a NEW tab — all for free, no JS. Here the href is a small HTML wrapper
  // (paperViewerUrlFor) so the paper's tab carries the app favicon + title.
  //
  // Touch devices (coarse pointer, no hover): open the RAW pdf in a NEW tab
  // (target="_blank"). We skip the wrapper because iOS Safari won't render an
  // embedded PDF. Same-tab navigation to the blob: URL would also leave the
  // SPA; on mobile the app page is usually too large to bfcache, so returning
  // from the PDF RELOADS it. A back gesture that lands by reloading the document
  // never fires popstate, so our back-button trap can't run and the next back
  // can step off the app entirely. Its own tab keeps the app's history intact.
  if (top.view && top.view.startsWith("talk:")) {
    const id = top.view.slice(5);
    const touch = typeof window !== "undefined" && window.matchMedia
      && window.matchMedia("(hover: none) and (pointer: coarse)").matches;
    const url = touch ? paperUrlFor(id) : paperViewerUrlFor(id);
    if (url) {
      const aProps = {
        class: "icon-btn",
        href: url,
        title: "Open paper",
        "aria-label": "Open paper",
        html: docIconSvg(),
      };
      if (touch) { aProps.target = "_blank"; aProps.rel = "noopener"; }
      slot.appendChild(el("a", aProps));
    }
  }
  if (tab === "me" && top.view === "list") {
    // The sync code's Paste and Copy (or Share).
    appendSyncControls(slot);
  } else if (tab === "sessions" && top.view === "list" && left) {
    // Sessions ROOT list, RIGHT corner (the left one says the day and time): a
    // single toggle between Expand All and
    // Collapse All for the inline session expansions. (There's no longer a
    // Home/reset control — tapping the Sessions tab itself returns to this
    // list; see switchTab.) When anything is expanded we offer Collapse All;
    // otherwise, if any session can be expanded, we offer Expand All. Both use
    // the same stroked double-chevron idiom (down = open below, up = close up)
    // so the corner's rendering style is stable as it toggles.
    if ((state.expandedSessions || []).length) {
      slot.appendChild(el("button", {
        class: "icon-btn over-plus",
        title: "Collapse all sessions",
        "aria-label": "Collapse all sessions",
        html: chevronsSvg("up", true),
        onclick: collapseAllSessions,
      }));
    } else if (expandableSessionIds().length) {
      slot.appendChild(el("button", {
        class: "icon-btn over-plus",
        title: "Expand all sessions",
        "aria-label": "Expand all sessions",
        html: chevronsSvg("down", true),
        onclick: expandAllSessions,
      }));
    }
  }
}

/* =============================================================== */
/* copy / paste                                                     */
/* =============================================================== */

function exportState() {
  const payload = {
    v: 1,
    schedule: state.schedule,
    // Per-id audit log of add/delete actions with timestamps. Lets the
    // receiving device merge by "latest action wins" so deletions
    // propagate across devices instead of being silently re-added by
    // a stale Copy from the other side. Old clients ignore this
    // field and fall back to the union-of-schedule behavior; new
    // clients reading an old code synthesize zero-timestamp adds.
    scheduleLog: state.scheduleLog || {},
    showPast: state.showPast,
    hiddenTypes: state.hiddenTypes,
    selectedDates: state.selectedDates,
    selectedTimes: state.selectedTimes,
    notes: state.notes,
    // Per-session running-delays (minutes). Old clients ignore this field;
    // new clients merge it (see importState).
    sessionDelays: state.sessionDelays,
    // Per-talk delays (minutes), the same way.
    talkDelays: state.talkDelays,
    // What is hidden and what was shown again, each with its time.
    hidden: state.hidden,
    // Wide-screen Me-pane width preference (CSS px; null = default 1/3).
    meWidth: state.meWidth,
    // NOTE: navigation state (activeTab / tabStacks / searchQuery) is
    // deliberately NOT carried — the code is schedule + preferences only, so an
    // import never yanks the receiver to a different tab/scroll. Old codes may
    // still include those fields; importState simply ignores them.
  };
  return "CONF2:" + packSyncPayload(payload);
}

/* ---- the sync code's packed form ("CONF2:") --------------------------
   A code is the payload above, packed tightly and base64-encoded. Almost all
   of a payload is the schedule log (one {op, ts} per item ever added or
   removed), so that part is written as bytes rather than as JSON text:

     2 bytes   check value over everything that follows
     varint    number of log entries, then for each, oldest first:
       5 bytes   the item's id ("S"/"T" + 8 letters, as one number)
       varint    (ms since the previous entry) * 3 + op (0 add, 1 del, 2 skip)
     the rest  UTF-8 JSON of everything else, holding only what differs from
               the defaults — and any log entry that does not fit the above

   `schedule` is not written: it is the log's "add" entries. Nothing is
   rounded or dropped, so unpacking gives back the same payload.
   importState still reads the older "CONF1:" codes (base64 of plain JSON). */
const SYNC_OPS = ["add", "del", "skip"];
const SYNC_ID_RE = /^[ST][a-z]{8}$/;

function syncCheck(bytes, from) {
  let h = 7;
  for (let i = from; i < bytes.length; i++) h = (h * 31 + bytes[i]) % 65521;
  return h;
}

function packSyncPayload(p) {
  const out = [0, 0];
  const varint = n => {
    while (n >= 128) { out.push((n % 128) + 128); n = Math.floor(n / 128); }
    out.push(n);
  };
  const rows = [], odd = {};
  const log = (p.scheduleLog && typeof p.scheduleLog === "object") ? p.scheduleLog : {};
  for (const id of Object.keys(log)) {
    const e = log[id];
    const op = e ? SYNC_OPS.indexOf(e.op) : -1;
    if (op >= 0 && SYNC_ID_RE.test(id) && Number.isSafeInteger(e.ts)
        && e.ts >= 0 && e.ts < 2e15 && Object.keys(e).length === 2) {
      rows.push([e.ts, id, op]);
    } else if (e && typeof e === "object") {
      odd[id] = e;
    }
  }
  rows.sort((a, b) => a[0] - b[0] || (a[1] < b[1] ? -1 : 1));
  varint(rows.length);
  let prev = 0;
  for (const [ts, id, op] of rows) {
    let n = 0;
    for (let i = 1; i < 9; i++) n = n * 26 + (id.charCodeAt(i) - 97);
    n = n * 2 + (id[0] === "T" ? 1 : 0);
    for (let i = 4; i >= 0; i--) out.push(Math.floor(n / Math.pow(256, i)) % 256);
    varint((ts - prev) * 3 + op);
    prev = ts;
  }
  const filled = o => o && typeof o === "object" && Object.keys(o).length > 0;
  const rest = {};
  if (filled(odd)) rest.l = odd;
  if (p.showPast) rest.p = p.showPast;
  if (filled(p.hiddenTypes)) rest.h = p.hiddenTypes;
  if (filled(p.selectedDates)) rest.d = p.selectedDates;
  if (filled(p.selectedTimes)) rest.t = p.selectedTimes;
  if (filled(p.notes)) rest.n = p.notes;
  if (filled(p.sessionDelays)) rest.s = p.sessionDelays;
  if (filled(p.talkDelays)) rest.td = p.talkDelays;
  if (filled(p.hidden)) rest.x = p.hidden;
  if (typeof p.meWidth === "number" && isFinite(p.meWidth)) rest.w = p.meWidth;
  if (filled(rest)) {
    for (const b of new TextEncoder().encode(JSON.stringify(rest))) out.push(b);
  }
  const check = syncCheck(out, 2);
  out[0] = check >> 8;
  out[1] = check & 255;
  let bin = "";
  for (const b of out) bin += String.fromCharCode(b);
  return btoa(bin).replace(/=+$/, "");
}

function unpackSyncPayload(text) {
  // Whatever a chat app or an email wrapped into the code is not part of it.
  const b64 = text.replace(/[^A-Za-z0-9+/]/g, "");
  let bin;
  try { bin = atob(b64 + "===".slice((b64.length + 3) % 4)); }
  catch (_) { throw new Error("The sync code is damaged."); }
  const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
  if (bytes.length < 3 || syncCheck(bytes, 2) !== bytes[0] * 256 + bytes[1]) {
    throw new Error("The sync code is damaged or incomplete.");
  }
  let at = 2;
  const varint = () => {
    let n = 0, m = 1, b;
    do { b = bytes[at++]; n += (b & 127) * m; m *= 128; } while (b & 128);
    return n;
  };
  const count = varint();
  const log = {};
  let ts = 0;
  for (let k = 0; k < count; k++) {
    let n = 0;
    for (let i = 0; i < 5; i++) n = n * 256 + bytes[at++];
    const kind = (n % 2) ? "T" : "S";
    n = Math.floor(n / 2);
    let letters = "";
    for (let i = 0; i < 8; i++) {
      letters = String.fromCharCode(97 + (n % 26)) + letters;
      n = Math.floor(n / 26);
    }
    const v = varint();
    ts += Math.floor(v / 3);
    log[kind + letters] = { op: SYNC_OPS[v % 3], ts };
  }
  const rest = (at < bytes.length)
    ? JSON.parse(new TextDecoder().decode(bytes.subarray(at))) : {};
  Object.assign(log, rest.l || {});
  return {
    v: 1,
    schedule: Object.keys(log).filter(id => log[id] && log[id].op === "add"),
    scheduleLog: log,
    showPast: rest.p || false,
    hiddenTypes: rest.h || [],
    selectedDates: rest.d || [],
    selectedTimes: rest.t || {},
    notes: rest.n || {},
    sessionDelays: rest.s || {},
    talkDelays: rest.td || {},
    hidden: rest.x || {},
    meWidth: (typeof rest.w === "number") ? rest.w : null,
  };
}

function importState(code) {
  code = (code || "").trim();
  // Tolerate codes pasted with wrapping quotes — straight or smart,
  // single, double, or backtick. People copying out of chat apps,
  // emails, or rich text editors often end up with the code already
  // wrapped (or the editor auto-wraps it on selection). Strip ONE
  // matched pair if present, then re-trim.
  const QUOTE_PAIRS = [
    ['"',  '"'],
    ["'",  "'"],
    ["`",  "`"],
    ["\u201C", "\u201D"],   // curly double  “ ”
    ["\u2018", "\u2019"],   // curly single  ‘ ’
    ["\u00AB", "\u00BB"],   // guillemets    « »
  ];
  for (const [open, close] of QUOTE_PAIRS) {
    if (code.length >= 2 && code.startsWith(open) && code.endsWith(close)) {
      code = code.slice(open.length, code.length - close.length).trim();
      break;
    }
  }
  // Some phone browsers take a copied "WORD:rest" for a web address and hand
  // it back with the part before the colon in lower case, so the prefix is
  // matched in any case. The rest of the code is case-sensitive and is not
  // touched.
  const head = /^conf([12])\s*:\s*/i.exec(code);
  if (!head) throw new Error("Not a valid sync code.");
  const body = code.slice(head[0].length);
  let data;
  if (head[1] === "2") {
    data = unpackSyncPayload(body);
  } else {
    // The earlier form: base64 of the payload's JSON.
    data = JSON.parse(decodeURIComponent(escape(atob(body))));
  }
  if (data.v !== 1) throw new Error("Unsupported version.");

  // SCHEDULE: per-id last-write-wins merge using the audit logs from
  // both sides. For each id we keep whichever {op, ts} has the larger
  // timestamp; ties favor incoming (a tie really only happens with the
  // zero-timestamp synthesized entries below, where it doesn't matter
  // because both sides agree the item is "added"). The current
  // `schedule` array is then rebuilt from the merged log — entries
  // with op "add" are in, "del" and "skip" are out.
  //
  // For sync codes from before the log existed (`data.scheduleLog`
  // missing) we synthesize a log from `data.schedule`. These are
  // marked LEGACY: when a legacy "add" meets a local entry we treat
  // the legacy add as authoritative, even if the local entry has a
  // newer timestamp. The reasoning: a pre-log code asserts "these
  // items are in my schedule" without timestamp information, and the
  // user is pasting it specifically to bring that content forward —
  // they almost certainly want the items to appear. Without this
  // special case, a local "del" entry created post-upgrade would
  // swallow legacy adds, so pre-existing schedules would never
  // propagate across devices that had any toggling done locally
  // after upgrade.
  const incomingSchedule = Array.isArray(data.schedule) ? data.schedule : [];
  const incomingHasLog = !!(data.scheduleLog && typeof data.scheduleLog === "object");
  const incomingLog = incomingHasLog
    ? data.scheduleLog
    : Object.fromEntries(incomingSchedule.map(id => [id, { op: "add", ts: 0, legacy: true }]));

  const localLog = state.scheduleLog || {};
  const mergedLog = {};
  const idsSeen = new Set([...Object.keys(localLog), ...Object.keys(incomingLog)]);
  let added = 0, removed = 0;
  const wasScheduled = new Set(state.schedule);
  for (const id of idsSeen) {
    const a = localLog[id];
    const b = incomingLog[id];
    let winner;
    if (a && b) {
      // Legacy adds beat any local entry (see comment above). Otherwise
      // it's a normal last-write-wins comparison.
      if (b.legacy && b.op === "add")      winner = b;
      else if (a.legacy && a.op === "add") winner = a;     // can't really happen now
      else                                  winner = (b.ts >= a.ts) ? b : a;
    } else {
      winner = a || b;
    }
    // Defensive: if the entry is malformed, drop the id from the log
    // entirely so it doesn't poison future merges. ("skip" — a talk taken
    // out of its scheduled session, see isSkipped — merges like any other
    // entry: it is simply the latest thing done to that talk.)
    if (!winner || !["add", "del", "skip"].includes(winner.op)) continue;
    // Strip the `legacy` marker before persisting — it was a transient
    // hint for THIS merge only. The merged entry should look like any
    // other entry going forward.
    mergedLog[id] = { op: winner.op, ts: Number(winner.ts) || 0 };
    const nowScheduled = (winner.op === "add");
    if (nowScheduled && !wasScheduled.has(id))  added++;
    if (!nowScheduled && wasScheduled.has(id))  removed++;
  }
  const merged = Object.keys(mergedLog)
    .filter(id => mergedLog[id].op === "add");

  // selectedDates: incoming is either the new field (an array of ISO
  // strings) OR — from an older sync code — the legacy `dateRange`
  // object {start, end}. Translate the legacy form by expanding the
  // contiguous range against the known conference days.
  let selDates;
  if (Array.isArray(data.selectedDates)) {
    selDates = data.selectedDates.slice();
  } else if (data.dateRange && typeof data.dateRange === "object") {
    const lo = data.dateRange.start || null;
    const hi = data.dateRange.end   || null;
    if (!lo && !hi) {
      selDates = [];
    } else {
      const loCmp = lo || "0000-00-00";
      const hiCmp = hi || "9999-99-99";
      selDates = ALL_DATES.filter(d => d >= loCmp && d <= hiCmp);
    }
  } else {
    selDates = [];
  }

  // NOTES: merge with what's already there. If the same key exists on
  // both sides, prefer the longer (or, on tie, the incoming) text —
  // hopefully the right call most of the time. Empty incoming notes
  // never overwrite a non-empty local one. Net effect: paste can ADD
  // notes from another device, but won't quietly wipe yours.
  const mergedNotes = Object.assign({}, state.notes || {});
  const incomingNotes = (data.notes && typeof data.notes === "object")
    ? data.notes : {};
  const _sessionIds = new Set(DATA.sessions.map(x => x.id));
  for (const key in incomingNotes) {
    if (_sessionIds.has(key)) continue;   // session notes are no longer kept
    const incoming = (incomingNotes[key] || "").toString();
    const existing = (mergedNotes[key] || "").toString();
    if (!incoming) continue;
    if (!existing || incoming.length > existing.length) {
      mergedNotes[key] = incoming;
    }
  }
  // Also strip any session-keyed notes that managed to creep in from
  // an earlier app version's local state.
  for (const key of Object.keys(mergedNotes)) {
    if (_sessionIds.has(key)) delete mergedNotes[key];
  }

  // SESSION DELAYS: additive merge, incoming wins where both name the same
  // session. Like notes, an import can ADD/UPDATE a shift from another device
  // but never silently clears a local one the incoming code doesn't mention.
  const mergedDelays = sanitizeDelays(state.sessionDelays);
  const incomingDelays = sanitizeDelays(data.sessionDelays);
  for (const id in incomingDelays) mergedDelays[id] = incomingDelays[id];
  // TALK DELAYS: the same.
  const mergedTalkDelays = sanitizeDelays(state.talkDelays);
  const incomingTalkDelays = sanitizeDelays(data.talkDelays);
  for (const id in incomingTalkDelays) mergedTalkDelays[id] = incomingTalkDelays[id];

  // HIDDEN ITEMS: per item, whichever device acted last wins, whether that
  // was hiding it or showing it again (the value's size is the time).
  const mergedHidden = sanitizeHidden(state.hidden);
  const incomingHidden = sanitizeHidden(data.hidden);
  for (const id in incomingHidden) {
    if (Math.abs(incomingHidden[id]) > Math.abs(mergedHidden[id] || 0)) {
      mergedHidden[id] = incomingHidden[id];
    }
  }

  // Navigation state (activeTab / tabStacks / searchQuery) is intentionally NOT
  // imported: the code no longer carries it, and we leave the receiver exactly
  // where it is. That's safe in both layouts — on narrow the Paste control only
  // exists on the Me root list (so you're already looking at the result), and
  // on wide the Me pane is permanently visible. Old codes that still include
  // those fields are simply ignored.
  Object.assign(state, {
    schedule:       merged,
    scheduleLog:    mergedLog,
    showPast:       (typeof data.showPast === "object" && data.showPast)
                      ? Object.values(data.showPast).some(Boolean)
                      : !!data.showPast,
    hiddenTypes:    Array.isArray(data.hiddenTypes) ? data.hiddenTypes : [],
    selectedDates:  contiguousDays(selDates),
    selectedTimes:  sanitizeSelectedTimes(data.selectedTimes, contiguousDays(selDates)),
    notes:          mergedNotes,
    sessionDelays:  mergedDelays,
    talkDelays:     mergedTalkDelays,
    hidden:         mergedHidden,
    // Adopt the incoming pane width if it's a sane number; otherwise keep
    // whatever this device already had. applyMeWidth() (called below)
    // re-clamps it to the current viewport.
    meWidth:        (typeof data.meWidth === "number" && isFinite(data.meWidth))
                      ? data.meWidth
                      : (state.meWidth ?? null),
    lastSyncAt:     Date.now(),
  });
  saveState();
  applyMeWidth();
  // Re-fold the merged delays into the item timestamps before painting so the
  // imported shifts take effect immediately across every view.
  applyDelays();
  render();
  return { added, removed };
}

/* Put text on the clipboard: true when it got there. The clipboard API first;
   where the browser refuses it (a phone's browser does for a file opened from
   a file manager or a cloud drive, though the tap was the user's), the older
   copy command, which copies what is selected and needs no permission. Only
   when both fail does the caller show the text to be copied by hand. */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {}
  const sel = document.getSelection();
  const ranges = [];
  if (sel) for (let i = 0; i < sel.rangeCount; i++) ranges.push(sel.getRangeAt(i));
  const had = document.activeElement;
  // Read-only, so a phone does not bring up its keyboard; 16px, so one that
  // zooms in on small inputs does not.
  const ta = el("textarea", { readonly: "", "aria-hidden": "true", tabindex: "-1" });
  ta.value = text;
  ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;padding:0;border:0;opacity:0;font-size:16px;";
  document.body.appendChild(ta);
  let ok = false;
  try {
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, text.length);
    ok = document.execCommand("copy");
  } catch (_) {}
  ta.remove();
  try {
    if (sel) { sel.removeAllRanges(); for (const r of ranges) sel.addRange(r); }
    if (had && had.focus && had !== document.body) had.focus({ preventScroll: true });
  } catch (_) {}
  return ok;
}

async function doCopy() {
  const code = exportState();
  // Note: we deliberately do NOT touch state.lastSyncAt here. "Last
  // sync" reflects when a code was last *pasted* (imported) into this
  // device, not when one was last copied out of it.
  if (await copyText(code)) flashToast(`Copied (${code.length} chars).`);
  else showCopySheet(code);
}

async function doPaste() {
  try {
    const code = await navigator.clipboard.readText();
    if (code && code.trim()) { doImport(code.trim()); return; }
  } catch (_) {}
  showPasteSheet();
}

/* The keyboard's paste (Ctrl+V, or ⌘V) anywhere in the app outside a text
   box imports a sync code from the clipboard. A paste the user makes is
   handed the clipboard as it is, without the question that some desktop
   browsers put to every read a button asks for (so there the Paste button
   takes a second click, and this takes none). Left alone: a paste into a
   text box (Find, a note, the Paste sheet), and anything on the clipboard
   that is not a sync code. */
const PASTE_KEYS = /Mac|iPhone|iPad/.test(navigator.platform || "") ? "\u2318V" : "Ctrl+V";
function looksLikeSyncCode(text) {
  // As importState reads it: perhaps in quotes, the prefix in any case. One
  // leading mark of any kind is allowed for, and the quote marks are not
  // listed: one written inside a regular expression is taken by the build's
  // minifier for the start of a string, and it then leaves the rest alone.
  return /^\W?\s*conf[12]\s*:/i.test((text || "").trim());
}
document.addEventListener("paste", (e) => {
  const inBox = (n) => !!n && n.nodeType === 1
    && (n.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(n.tagName));
  if (inBox(e.target) || inBox(document.activeElement)) return;
  const text = e.clipboardData ? e.clipboardData.getData("text") : "";
  if (!looksLikeSyncCode(text)) return;
  e.preventDefault();
  doImport(text.trim());
});

function doImport(code) {
  try {
    const { added, removed } = importState(code);
    const pluralize = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
    if (added === 0 && removed === 0) {
      flashToast("Nothing new — already in sync.");
    } else if (removed === 0) {
      flashToast(`Added ${pluralize(added, "item")}.`);
    } else if (added === 0) {
      flashToast(`Removed ${pluralize(removed, "item")}.`);
    } else {
      flashToast(`Added ${added}, removed ${removed}.`);
    }
  }
  catch (e) { window.alert("Couldn’t import: " + e.message); }
}

/* Generic sync sheet — replaces window.prompt() so iOS users get a
   styled in-app card instead of the browser dialog. */
function showSyncSheet({ title, hint, value, readOnly, primaryLabel, onPrimary }) {
  // Remove any existing sheet first.
  document.querySelectorAll(".sheet-overlay").forEach(o => o.remove());

  const overlay = el("div", { class: "sheet-overlay" });
  const card    = el("div", { class: "sheet-card" });
  card.appendChild(el("h2", { class: "sheet-title" }, title));
  if (hint) card.appendChild(el("p", { class: "sheet-hint" }, hint));

  const ta = el("textarea", {
    class: "sheet-textarea",
    rows: 4,
    spellcheck: "false",
    autocapitalize: "off",
    autocorrect: "off",
  });
  if (value)    ta.value = value;
  if (readOnly) ta.readOnly = true;
  card.appendChild(ta);

  const btns = el("div", { class: "sheet-btns" });
  const cancel  = el("button", { class: "sheet-btn sheet-btn-cancel" }, "Cancel");
  const primary = el("button", { class: "sheet-btn sheet-btn-primary" }, primaryLabel);
  btns.appendChild(cancel);
  btns.appendChild(primary);
  card.appendChild(btns);
  overlay.appendChild(card);
  document.body.appendChild(overlay);

  const close = () => overlay.remove();
  cancel.addEventListener("click", close);
  overlay.addEventListener("click", e => { if (e.target === overlay) close(); });
  // Stop card taps from bubbling to the overlay close handler.
  card.addEventListener("click", e => e.stopPropagation());

  // Focus + select after the DOM has settled. The focus must happen
  // inside the same gesture for iOS to pop the keyboard / paste menu.
  requestAnimationFrame(() => {
    ta.focus();
    if (readOnly) ta.select();
  });

  // For paste mode: auto-import as soon as the user pastes.
  if (!readOnly) {
    ta.addEventListener("paste", () => {
      // Wait for the textarea to actually contain the pasted value.
      setTimeout(() => {
        const v = ta.value.trim();
        if (v) { close(); onPrimary(v); }
      }, 30);
    });
  }

  primary.addEventListener("click", () => {
    if (readOnly) { close(); return; }
    const v = ta.value.trim();
    if (!v) { close(); return; }
    close();
    onPrimary(v);
  });
}

/* A yes/no sheet in the style of the sync sheets: a title, a line of
   explanation, Cancel and one action button (red when `danger`). Esc, a tap
   outside the card and Cancel all dismiss it; only the action button calls
   `onConfirm`. */
function showConfirmSheet({ title, hint, confirmLabel, danger, onConfirm }) {
  document.querySelectorAll(".sheet-overlay").forEach(o => o.remove());

  const overlay = el("div", { class: "sheet-overlay" });
  const card    = el("div", { class: "sheet-card", role: "alertdialog", "aria-modal": "true" });
  card.appendChild(el("h2", { class: "sheet-title" }, title));
  if (hint) card.appendChild(el("p", { class: "sheet-hint" }, hint));

  const btns   = el("div", { class: "sheet-btns" });
  const cancel = el("button", { class: "sheet-btn sheet-btn-cancel", type: "button" }, "Cancel");
  const ok     = el("button", {
    class: "sheet-btn " + (danger ? "sheet-btn-danger" : "sheet-btn-primary"), type: "button",
  }, confirmLabel);
  btns.appendChild(cancel);
  btns.appendChild(ok);
  card.appendChild(btns);
  overlay.appendChild(card);
  document.body.appendChild(overlay);

  const onKey = (e) => {
    if (e.key !== "Escape") return;
    e.stopPropagation(); e.preventDefault();
    close();
  };
  const close = () => {
    overlay.remove();
    document.removeEventListener("keydown", onKey, true);
  };
  document.addEventListener("keydown", onKey, true);
  cancel.addEventListener("click", close);
  overlay.addEventListener("click", e => { if (e.target === overlay) close(); });
  card.addEventListener("click", e => e.stopPropagation());
  ok.addEventListener("click", () => { close(); onConfirm(); });
  requestAnimationFrame(() => cancel.focus());
}

/* The Me page's "Reset" button: ask, then start over. */
function confirmResetConference() {
  showConfirmSheet({
    title: "Reset Conference?",
    hint:  "This clears everything saved on this device for "
         + (DATA.conference_name || "this conference")
         + ": your schedule, notes, filters and settings. Other devices are not affected. "
         + "This cannot be undone.",
    confirmLabel: "Reset",
    danger: true,
    onConfirm: resetConference,
  });
}

/* Forget everything this device holds for the conference and show it as on a
   first visit. The saved state is REMOVED from local storage (not rewritten
   as defaults: nothing is stored again until the next change), the in-memory
   state and everything derived from it start afresh, and the page is drawn
   again. Pending debounced saves are dropped first, or one could write the
   old notes or scroll position straight back. */
function resetConference() {
  if (_notesSaveTimer)  { clearTimeout(_notesSaveTimer);  _notesSaveTimer  = null; }
  if (_scrollSaveTimer) { clearTimeout(_scrollSaveTimer); _scrollSaveTimer = null; }
  try { localStorage.removeItem(STORAGE_KEY); } catch (_) {}

  state = defaultState();
  _undoStack = []; _redoStack = []; _undoBatch = null; _undoBatchDepth = 0;
  _dirtyScheduled = null;
  _selIds = new Set(); _selCursorId = null; _selAnchorId = null;
  _selPillIdx = -1; _selActive = false;

  applyDelays();     // the item times go back to the program's
  applyFontScale();
  applyMeWidth();
  document.querySelectorAll(".sheet-overlay").forEach(o => o.remove());
  render();
  flashToast("Conference reset.");
}

function showCopySheet(code) {
  showSyncSheet({
    title: "Copy sync code",
    hint:  "Long-press the text and choose Copy, then paste it on your other device.",
    value: code,
    readOnly: true,
    primaryLabel: "Done",
  });
}

function showPasteSheet() {
  showSyncSheet({
    title: "Paste sync code",
    hint:  "Long-press the box and choose Paste — it’ll import automatically.",
    readOnly: false,
    primaryLabel: "Import",
    onPrimary: doImport,
  });
}

/* =============================================================== */
/* Export / Import — Copy / Paste (with optional Share)             */
/* =============================================================== */

/* The Me header carries two icon buttons: Paste (import) and, for export,
   either Copy or Share. Which export icon appears is a LOCAL, per-device
   setting (state.exportMethod: "copy" | "share") chosen in the Settings block
   — and Share is only offered where the device exposes a share sheet
   (navigator.share). The setting is deliberately NOT in the sync payload, so it
   never travels between devices; Copy and Share carry the same code. */

/* Material-style share glyph (three connected nodes), sized to match the other
   header icon glyphs (1em). */
function shareSvg() {
  return '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
       + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
       + 'stroke-linejoin="round" aria-hidden="true">'
       + '<circle cx="18" cy="5" r="2.6"></circle>'
       + '<circle cx="6" cy="12" r="2.6"></circle>'
       + '<circle cx="18" cy="19" r="2.6"></circle>'
       + '<line x1="8.3" y1="13.3" x2="15.7" y2="17.7"></line>'
       + '<line x1="15.7" y1="6.3" x2="8.3" y2="10.7"></line>'
       + '</svg>';
}

/* The Paste and Copy marks, drawn in the stroke of the other top-bar icons and
   centred in their box. They were font glyphs, which each font places at its
   own height, so they stood above or below the title beside them. Paste is an
   arrow into a corner; Copy is two overlapping sheets. */
function pasteSvg() {
  return '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
       + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
       + 'stroke-linejoin="round" aria-hidden="true">'
       + '<polyline points="19.5 6.5 19.5 19.5 6.5 19.5"></polyline>'
       + '<line x1="4.5" y1="4.5" x2="14.5" y2="14.5"></line>'
       + '<polyline points="8.5 14.5 14.5 14.5 14.5 8.5"></polyline>'
       + '</svg>';
}
function copySvg() {
  return '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
       + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
       + 'stroke-linejoin="round" aria-hidden="true">'
       + '<rect x="3.5" y="3.5" width="11" height="11" rx="1"></rect>'
       + '<rect x="9.5" y="9.5" width="11" height="11" rx="1"></rect>'
       + '</svg>';
}

/* Build the Paste + (Copy|Share) icon pair into a header slot. Same builder for
   the narrow top-bar extras and the wide Me-pane header. */
function appendSyncControls(container) {
  container.appendChild(el("button", {
    class: "icon-btn", title: `Paste sync code (${PASTE_KEYS})`, "aria-label": "Paste sync code",
    html: pasteSvg(),
    onclick: (e) => { e.stopPropagation(); doPaste(); },
  }));
  if (state.exportMethod === "share" && navigator.share) {
    container.appendChild(el("button", {
      class: "icon-btn", title: "Share sync code", "aria-label": "Share sync code",
      html: shareSvg(),
      onclick: (e) => { e.stopPropagation(); doShare(); },
    }));
  } else {
    container.appendChild(el("button", {
      class: "icon-btn", title: "Copy sync code", "aria-label": "Copy sync code",
      html: copySvg(),
      onclick: (e) => { e.stopPropagation(); doCopy(); },
    }));
  }
}

/* Share the sync code through the OS share sheet. Runs inside the click gesture
   (no awaits precede navigator.share). */
async function doShare() {
  try { await navigator.share({ text: exportState() }); } catch (_) {}
}

/* Rebuild just the header icon buttons after the Copy/Share setting changes —
   no content re-render, so the Settings scroll position is left undisturbed. */
function _refreshSyncHeader() {
  if ($("#topbar-extra")) renderTopbarExtras(state.activeTab, { view: currentTopView() });
  const extra = $("#me-pane-extra");
  if (extra) { extra.innerHTML = ""; appendSyncControls(extra); }
}

/* Settings block (under the row of buttons): the line that says when the
   schedule was last synced ("Never synced" before the first time), and beside
   it a Copy / Share toggle, as the two icons, that picks which export icon the
   header shows. The toggle is only there when the device has a share sheet —
   otherwise Copy is the only choice and there is nothing to toggle. */
function appendSyncRow(sec) {
  const row = el("div", { class: "sync-row" },
    [el("span", { class: "sync-note" }, formatLastSync(state.lastSyncAt) || "Never synced")]);
  sec.appendChild(row);
  if (!navigator.share) return;
  const seg = el("div", { class: "seg", role: "group", "aria-label": "Sync code button" });
  const cur = (state.exportMethod === "share") ? "share" : "copy";
  for (const o of [{ v: "copy", label: "Copy the sync code", svg: copySvg() },
                   { v: "share", label: "Share the sync code", svg: shareSvg() }]) {
    const b = el("button", {
      class: "seg-btn" + (cur === o.v ? " active" : ""), type: "button",
      title: o.label, "aria-label": o.label, "aria-pressed": String(cur === o.v),
      html: o.svg,
    });
    b.addEventListener("click", () => {
      if (state.exportMethod === o.v) return;
      state.exportMethod = o.v; saveState();
      [...seg.children].forEach(c => {
        c.classList.remove("active"); c.setAttribute("aria-pressed", "false");
      });
      b.classList.add("active"); b.setAttribute("aria-pressed", "true");
      _refreshSyncHeader();
    });
    seg.appendChild(b);
  }
  row.appendChild(seg);
}

/* =============================================================== */
/* Notes (per session / per talk)                                   */
/* =============================================================== */

/* Auto-size a textarea to its content's height — no internal scroll
   bar, the page scrolls instead. Capped at 60 vh as a safety net for
   very long entries. */
function _autosizeNotes(ta) {
  ta.style.height = "auto";
  const px = Math.min(ta.scrollHeight, window.innerHeight * 0.6);
  ta.style.height = `${px}px`;
}

let _notesSaveTimer = null;
function _scheduleNotesSave() {
  if (_notesSaveTimer) clearTimeout(_notesSaveTimer);
  _notesSaveTimer = setTimeout(() => { saveState(); _notesSaveTimer = null; }, 400);
}

function appendNotesBox(container, itemId, opts) {
  opts = opts || {};
  const title = opts.title || "Notes";
  const placeholder = opts.placeholder || "Add a note…";
  if (!state.notes) state.notes = {};
  const initial = (state.notes[itemId] || "");

  const section = el("section", { class: "notes-section" });
  // The page-level "general conference notes" box (tall) gets a brighter
  // heading via its own class, so it doesn't depend on view-scoping CSS.
  const titleClass = opts.tall ? "section-title section-title--bright"
                               : "section-title";
  // When asked, the heading becomes a row: the label on the left and a compact
  // copy-everything control (icon + "Copy all") on the right. The control sits
  // OVER the whole Notes section rather than glued to the box, signalling it
  // acts on more than the visible text; the post-copy toast names the scope.
  if (opts.copyAll) {
    const head = el("div", { class: titleClass + " notes-head" });
    head.appendChild(el("span", {}, title));
    const copyBtn = el("button", {
      class: "notes-copy-all",
      type: "button",
      title: "Copy all notes — these plus every talk's notes",
      "aria-label": "Copy all notes, including every talk's notes",
      onclick: () => doCopyNotes(),
    }, [
      // Two-overlapping-sheets copy glyph, drawn as inline SVG so it inherits
      // currentColor and scales with the button's font size.
      el("span", { class: "notes-copy-ico", html:
        '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
        + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        + 'stroke-linejoin="round" aria-hidden="true">'
        + '<rect x="9" y="9" width="11" height="11" rx="2"></rect>'
        + '<path d="M5 15V5a2 2 0 0 1 2-2h10"></path></svg>' }),
      el("span", { class: "notes-copy-label" }, "Copy all"),
    ]);
    head.appendChild(copyBtn);
    section.appendChild(head);
  } else {
    section.appendChild(el("div", { class: titleClass }, title));
  }

  const ta = el("textarea", {
    class: opts.tall ? "notes-textarea notes-textarea--tall" : "notes-textarea",
    placeholder: placeholder,
    rows: opts.tall ? "4" : "2",
    spellcheck: "true",
    autocapitalize: "sentences",
  });
  // Set initial value via property (not attribute) so newlines survive.
  ta.value = initial;

  ta.addEventListener("input", () => {
    const v = ta.value;
    if (v.trim() === "") {
      delete state.notes[itemId];
    } else {
      state.notes[itemId] = v;
    }
    _scheduleNotesSave();
    _autosizeNotes(ta);
  });
  // Save on blur immediately so closing the view doesn't drop a pending
  // debounce.
  ta.addEventListener("blur", () => {
    if (_notesSaveTimer) {
      clearTimeout(_notesSaveTimer);
      _notesSaveTimer = null;
      saveState();
    }
  });

  section.appendChild(ta);
  container.appendChild(section);

  // Size after insertion (scrollHeight isn't meaningful until in DOM).
  requestAnimationFrame(() => _autosizeNotes(ta));
}

/* Unique calendar dates the conference spans (derived from session
   start times). Used as the bounds + preset chips on the date-range
   sheet. */
const ALL_DATES = (() => {
  const set = new Set();
  for (const s of DATA.sessions) {
    if (s.start_ts) set.add(s.start_ts.slice(0, 10));
  }
  for (const t of DATA.talks) {
    if (t.start_ts) set.add(t.start_ts.slice(0, 10));
  }
  return [...set].sort();
})();

function _fmtDayShort(iso) {
  // 'YYYY-MM-DD' -> 'Tue · May 19'
  const d = new Date(iso + "T00:00:00");
  return `${_DAY[d.getDay()].slice(0,3)} · ${_MON[d.getMonth()]} ${d.getDate()}`;
}

function dateRangeIsActive() {
  return (state.selectedDates || []).length > 0;
}

/* A bar button is lit (.on) while it is hiding something. */
function setBarButton(sel, on) {
  const btn = $(sel);
  if (!btn) return;
  btn.classList.toggle("on", !!on);
  btn.setAttribute("aria-pressed", on ? "true" : "false");
}

/* "Past": lit while what is over is left out of the lists (state.showPast
   off, as it is until the conference ends). */
function updateConcludedButton() {
  setBarButton("#show-past", !state.showPast);
}

/* "Days": lit while a range short of the whole conference is set. */
function updateDateRangeLabel() {
  setBarButton("#date-range-toggle", dateRangeIsActive());
}

/* ---- per-day time window --------------------------------------------
   A day in selectedDates may be narrowed to a window of clock hours
   (selectedTimes[iso] = {from: 9, to: 13} = after 9 AM, before 1 PM). Items
   on that day then show only when they overlap the window. */

/* The selection is a contiguous range of calendar days. Older builds let
   single days be picked, so a saved or synced list may have gaps: fill them,
   first day to last. Days with no programme simply match nothing. */
function contiguousDays(list) {
  const days = (Array.isArray(list) ? list : [])
    .filter(d => typeof d === "string" && /^\d{4}-\d{2}-\d{2}$/.test(d)).sort();
  if (days.length < 2) return days;
  const out = [];
  const d = new Date(days[0] + "T00:00:00"), last = days[days.length - 1];
  for (let i = 0; i < 366; i++) {
    const iso = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0")
      + "-" + String(d.getDate()).padStart(2, "0");
    out.push(iso);
    if (iso >= last) break;
    d.setDate(d.getDate() + 1);
  }
  return out;
}

/* Drop anything malformed: only days in `days`, integer hours, from < to. */
function sanitizeSelectedTimes(raw, days) {
  const out = {};
  if (!raw || typeof raw !== "object") return out;
  for (const day of (Array.isArray(days) ? days : [])) {
    const w = raw[day];
    if (!w || typeof w !== "object") continue;
    const from = w.from, to = w.to;
    if (Number.isInteger(from) && Number.isInteger(to)
        && from >= 0 && to <= 24 && from < to) out[day] = { from, to };
  }
  return out;
}

/* [first, last] clock hours the programme occupies on `iso`; the window
   pickers offer `first` … `last + 1`. */
function dayHourSpan(iso) {
  let lo = 24, hi = -1;
  for (const x of [...DATA.sessions, ...DATA.talks]) {
    if (!x.start_ts || x.start_ts.slice(0, 10) !== iso) continue;
    const st = tsToDate(x.start_ts); if (!st) continue;
    const en = tsToDate(x.end_ts) || st;
    lo = Math.min(lo, st.getHours());
    // An item ending exactly on the hour doesn't occupy that hour.
    const endH = (en.getMinutes() || en.getSeconds()) ? en.getHours() : en.getHours() - 1;
    hi = Math.max(hi, st.getHours(), endH);
  }
  return hi < lo ? [0, 23] : [lo, hi];
}

function _fmtHour(h) {
  if (h === 24) return "midnight";
  return `${h % 12 || 12} ${h >= 12 ? "PM" : "AM"}`;
}

/* Does the item overlap the window (clock hours, same day as its start)? */
function itemInTimeWindow(it, w) {
  const st = tsToDate(it.start_ts); if (!st) return true;
  const en = tsToDate(it.end_ts) || st;
  const sMin = st.getHours() * 60 + st.getMinutes();
  let eMin = en.getHours() * 60 + en.getMinutes();
  if (eMin <= sMin) eMin = sMin + 1;        // no/zero-length end: a point in time
  return sMin < w.to * 60 && eMin > w.from * 60;
}

/* The bottom controls bar ("Filter:" and its three buttons) is a single
   non-wrapping centered row. As the text-size multiplier grows it can get
   wider than the screen; when that happens we drop the "Filter:" prefix —
   the lowest-value text there — to claw back width. We always restore it
   first, then measure: the label is the narrowest element, so hiding it can
   never re-trigger overflow, hence no flicker loop. Deferred via rAF so the
   measurement runs against settled layout. */
function fitBottomControls() {
  const bar = $("#bottom-controls");
  const lab = $("#show-me-label");
  if (!bar || !lab) return;
  requestAnimationFrame(() => {
    if (bar.hidden) return;
    bar.classList.remove("compact");          // measure with label shown
    if (bar.scrollWidth > bar.clientWidth + 1) {
      bar.classList.add("compact");           // overflowing -> drop "Filter:"
    }
  });
}

function showDateRangeSheet() {
  document.querySelectorAll(".sheet-overlay").forEach(o => o.remove());

  const overlay = el("div", { class: "sheet-overlay" });
  const card    = el("div", { class: "sheet-card" });
  // The title, and across from it "Whole conference", which sets the range
  // below back to everything (made further down, once the range exists).
  const head = el("div", { class: "dr-head" });
  head.appendChild(el("h2", { class: "sheet-title" }, "Days"));
  card.appendChild(head);

  // Working copy — the moment to show from (After) and up to (Before), each a
  // conference day plus a clock hour. Applied on Done, so Cancel can bail
  // cleanly. Stored as the list of days in between plus windows on the first
  // and last day (selectedDates / selectedTimes), which is what the filter,
  // the label and the sync code already understand; the whole conference is
  // stored as no selection at all.
  const first = ALL_DATES[0], last = ALL_DATES[ALL_DATES.length - 1];
  const spanOf = (iso) => dayHourSpan(iso);                 // [first, last] hour
  const known = new Set(ALL_DATES);
  const sel = (state.selectedDates || []).filter(d => known.has(d)).sort();
  const win = state.selectedTimes || {};
  let aDay = sel.length ? sel[0] : first;                   // After
  let bDay = sel.length ? sel[sel.length - 1] : last;       // Before
  let aH = (sel.length && win[aDay]) ? win[aDay].from : spanOf(aDay)[0];
  let bH = (sel.length && win[bDay]) ? win[bDay].to   : spanOf(bDay)[1] + 1;
  // And whether what is already over is listed too ("Concluded").

  const afterIsLater = () => aDay > bDay || (aDay === bDay && aH >= bH);
  const isWhole = () => aDay === first && aH <= spanOf(first)[0]
                     && bDay === last  && bH >= spanOf(last)[1] + 1;

  const body = el("div", { class: "dr-range" });
  const n = ALL_DATES.length;
  const at = (iso) => ALL_DATES.indexOf(iso);
  // Either end may have been set past the other: bring the other end along.
  const keepOrderFromA = () => {
    if (afterIsLater()) { bDay = aDay; bH = Math.min(aH + 1, spanOf(bDay)[1] + 1); }
  };
  const keepOrderFromB = () => {
    if (afterIsLater()) { aDay = bDay; aH = Math.max(bH - 1, spanOf(aDay)[0]); }
  };
  // A day's name under the track: "Mon 14", or the date alone when there are
  // too many days for names to fit.
  const tick = (iso) => {
    const d = new Date(iso + "T00:00:00");
    return n > 8 ? String(d.getDate()) : `${_DAY[d.getDay()].slice(0, 3)} ${d.getDate()}`;
  };
  const weekday = (iso) => _DAY[new Date(iso + "T00:00:00").getDay()].slice(0, 3);

  // The days. A conference of one day has none to choose between.
  let paintSlider = () => {};
  if (n > 1) {
    const slider = el("div", { class: "dr-slider" });
    const track  = el("div", { class: "dr-track" });
    const fill   = el("div", { class: "dr-fill" });
    track.appendChild(fill);
    const pos = (i) => ((i + 0.5) / n * 100) + "%";
    const stops = ALL_DATES.map((iso, i) => {
      const dot = el("span", { class: "dr-stop" });
      dot.style.left = pos(i);
      track.appendChild(dot);
      return dot;
    });
    const knob = (label) => el("button", {
      class: "dr-knob", type: "button", role: "slider", "aria-label": label,
      "aria-valuemin": "0", "aria-valuemax": String(n - 1) });
    const kA = knob("First day"), kB = knob("Last day");
    track.appendChild(kA);
    track.appendChild(kB);
    slider.appendChild(track);
    const scale = el("div", { class: "dr-scale" });
    const names = ALL_DATES.map(iso => {
      const m = el("span", {}, tick(iso));
      scale.appendChild(m);
      return m;
    });
    slider.appendChild(scale);
    body.appendChild(slider);

    paintSlider = () => {
      const a = at(aDay), b = at(bDay);
      kA.style.left = pos(a);
      kB.style.left = pos(b);
      fill.style.left = pos(a);
      fill.style.width = ((b - a) / n * 100) + "%";
      for (const [k, i, iso] of [[kA, a, aDay], [kB, b, bDay]]) {
        k.setAttribute("aria-valuenow", String(i));
        k.setAttribute("aria-valuetext", _fmtDayShort(iso));
      }
      names.forEach((m, i) => m.classList.toggle("on", i >= a && i <= b));
      stops.forEach((d, i) => d.classList.toggle("on", i > a && i < b));
    };

    // Move one end to day `i`. The ends do not pass each other. A day that
    // changes starts from (or runs until) that day's own first (last) hour.
    const moveEnd = (end, i) => {
      if (end === "a") {
        i = Math.min(i, at(bDay));
        if (i === at(aDay)) return;
        aDay = ALL_DATES[i]; aH = spanOf(aDay)[0]; keepOrderFromA();
      } else {
        i = Math.max(i, at(aDay));
        if (i === at(bDay)) return;
        bDay = ALL_DATES[i]; bH = spanOf(bDay)[1] + 1; keepOrderFromB();
      }
      paint();
    };
    const dayAt = (x) => {
      const r = track.getBoundingClientRect();
      return Math.max(0, Math.min(n - 1, Math.floor((x - r.left) / r.width * n)));
    };
    // Which end a press at `x` (over day `i`) takes: the nearer one. With
    // both ends on one day, the side the finger goes to says which; a press
    // on that day itself waits for the finger to move.
    const endFor = (i, x) => {
      const a = at(aDay), b = at(bDay);
      if (a === b) return i < a ? "a" : (i > b ? "b" : null);
      const r = track.getBoundingClientRect();
      const xa = r.left + (a + 0.5) / n * r.width, xb = r.left + (b + 0.5) / n * r.width;
      return Math.abs(x - xa) <= Math.abs(x - xb) ? "a" : "b";
    };
    let held = false, end = null;
    slider.addEventListener("pointerdown", (e) => {
      if (e.button) return;
      held = true;
      try { slider.setPointerCapture(e.pointerId); } catch (_) {}
      const i = dayAt(e.clientX);
      end = endFor(i, e.clientX);
      if (end) moveEnd(end, i);
    });
    slider.addEventListener("pointermove", (e) => {
      if (!held) return;
      const i = dayAt(e.clientX);
      if (!end) end = endFor(i, e.clientX);
      if (end) moveEnd(end, i);
    });
    const letGo = () => { held = false; end = null; };
    slider.addEventListener("pointerup", letGo);
    slider.addEventListener("pointercancel", letGo);
    // From the keyboard: the arrows move the handle that has the focus.
    for (const [k, which] of [[kA, "a"], [kB, "b"]]) {
      k.addEventListener("keydown", (e) => {
        const i = at(which === "a" ? aDay : bDay);
        const to = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1,
                     Home: 0, End: n - 1 }[e.key];
        if (to === undefined) return;
        e.preventDefault();
        moveEnd(which, Math.max(0, Math.min(n - 1, to)));
      });
    }
  }

  // The hours: when the first day starts from, and when the last runs until.
  const trim = el("div", { class: "dr-trim" });
  body.appendChild(trim);
  const paintTrim = () => {
    trim.innerHTML = "";
    const hourPick = (text, label, hour, hourMin, hourMax, onHour) => {
      const lab = el("label", {}, text);
      const wrap = el("span", { class: "dr-trim-pick" });
      const sel = el("select", { "aria-label": label });
      for (let h = hourMin; h <= hourMax; h++) {
        const o = el("option", { value: String(h) }, _fmtHour(h));
        if (h === hour) o.selected = true;
        sel.appendChild(o);
      }
      sel.addEventListener("change", () => { onHour(+sel.value); paint(); });
      wrap.appendChild(sel);
      lab.appendChild(wrap);
      return lab;
    };
    const [aLo, aHi] = spanOf(aDay), [bLo, bHi] = spanOf(bDay);
    const one = aDay === bDay;
    trim.appendChild(hourPick((n > 1 ? weekday(aDay) + " from" : "From"),
      "Starting hour", aH, aLo, aHi, (h) => { aH = h; keepOrderFromA(); }));
    trim.appendChild(hourPick((n > 1 && !one ? weekday(bDay) + " until" : "until"),
      "Ending hour", bH, bLo + 1, bHi + 1, (h) => { bH = h; keepOrderFromB(); }));
  };

  const paint = () => { paintSlider(); paintTrim(); whole.disabled = isWhole(); };
  const whole = el("button", { class: "dr-hours-link", type: "button",
    onclick: () => { aDay = first; aH = spanOf(first)[0]; bDay = last; bH = spanOf(last)[1] + 1; paint(); } },
    "Whole conference");
  head.appendChild(whole);
  paint();
  card.appendChild(body);

  const btns   = el("div", { class: "sheet-btns" });
  const cancel = el("button", { class: "sheet-btn sheet-btn-cancel" }, "Cancel");
  const done   = el("button", { class: "sheet-btn sheet-btn-primary" }, "Done");
  btns.appendChild(cancel);
  btns.appendChild(done);
  card.appendChild(btns);
  overlay.appendChild(card);
  document.body.appendChild(overlay);

  const close = () => overlay.remove();
  cancel.addEventListener("click", close);
  overlay.addEventListener("click", e => { if (e.target === overlay) close(); });
  card.addEventListener("click", e => e.stopPropagation());
  done.addEventListener("click", () => {
    const days = isWhole() ? [] : ALL_DATES.filter(d => d >= aDay && d <= bDay);
    const wins = {};
    if (days.length) {
      const [aLo, aHi] = spanOf(aDay), [bLo, bHi] = spanOf(bDay);
      const trimA = aH > aLo, trimB = bH < bHi + 1;    // a trim that doesn't shorten the day isn't stored
      if (aDay === bDay) {
        if (trimA || trimB) wins[aDay] = { from: aH, to: bH };
      } else {
        if (trimA) wins[aDay] = { from: aH, to: aHi + 1 };
        if (trimB) wins[bDay] = { from: bLo, to: bH };
      }
    }
    state.selectedDates = days;
    state.selectedTimes = wins;
    saveState();
    close();
    // Changing what shows alters the list above the fold; keep place.
    rerenderPreservingAnchor();
  });
}

/* A short message over the list. With `undo`, an Undo button under the
   message takes back what it reports, and the message stays long enough
   to reach it. */
function flashToast(msg, undo) {
  document.querySelectorAll(".toast").forEach(t => t.remove());
  const t = undo
    ? el("div", { class: "toast has-act" }, [
        el("div", { class: "toast-msg" }, msg),
        el("button", { class: "toast-act", type: "button",
                       onclick: () => { t.remove(); undo(); } }, "Undo"),
      ])
    : el("div", { class: "toast" }, msg);
  document.body.appendChild(t);
  requestAnimationFrame(() => t.classList.add("show"));
  setTimeout(() => {
    t.classList.remove("show");
    setTimeout(() => t.remove(), 350);
  }, undo ? 5000 : 2200);
}

/* =============================================================== */
/* sticky day and time rows                                         */
/* =============================================================== */

/* Keep the sticky day and time rows of one list (`scope`: #content or the
   wide layout's #me-content) right as it scrolls or is redrawn:
     - how much room the day row takes at the top (--stuck-date-h), which is
       where the time row sticks;
     - which rows are at the top (.stuck), and so are drawn over the list. */
const STUCK_KEEP = 4;   // held day rows, and time rows, kept as drawn layers

/* True where a list's bar shows the day and time and the list's own rows do
   not stick: the Sessions and Talks lists, the Me schedule, and always the
   wide layout's Me pane (`scope` #me-content). */
function barShowsDayTime(scope) {
  if (scope && scope.id === "me-content") return true;
  const b = document.body.dataset;
  return ((b.activeTab === "sessions" || b.activeTab === "talks") && b.activeView === "list")
      || (b.activeTab === "me" && b.activeView === "schedule");
}
/* The day/time block of a list's bar: the top bar's, or the Me pane header's. */
function barDayTimeBox(scope) {
  return scope.id === "content" ? $("#topbar-dt")
       : scope.id === "me-content" ? $("#me-pane-dt") : null;
}
/* The part of the day a time row's text ("7:30 AM") is in, in a word. The
   "Now" row, whose text is not a time, is in the part the clock is at. */
function partOfDay(text) {
  const m = /^(\d{1,2}):\d{2}\s*([AP]M)$/i.exec((text || "").trim());
  const h = m ? (+m[1] % 12) + (m[2].toUpperCase() === "PM" ? 12 : 0)
              : new Date(nowMs()).getHours();
  return h < 12 ? "Morning" : h < 17 ? "Afternoon" : "Evening";
}
/* Put a day row's and a time row's text in a bar's block (`box`), with a copy
   of the time row's expand control (which works the row's own). On the Me
   schedule every time is beside its bubble (its rows are marked th-beside
   or th-in, see addTimeRowText), so there the block says only which part of
   the day the list is at. */
function setBarDayTime(box, dayRow, timeRow) {
  if (!box) return;
  const dEl = box.querySelector(".tb-date");
  const tEl = box.querySelector(".tb-time-text");
  const btn = box.querySelector(".tb-toggle");
  // The bar has little room, and the days of the week differ a lot in
  // length, so it shows the first three letters: "Wed · Jan 6".
  const dText = dayRow ? dayRow.textContent : "";
  const tSpan = timeRow ? timeRow.querySelector(".th-text") : null;
  let tText = tSpan ? tSpan.textContent : "";
  if (timeRow && (timeRow.classList.contains("th-beside") || timeRow.classList.contains("th-in"))) {
    tText = partOfDay(tText);
  }
  if (dEl.textContent !== dText) dEl.textContent = dText;
  if (tEl.textContent !== tText) tEl.textContent = tText;
  box._timeRow = timeRow || null;
  const from = timeRow ? timeRow.querySelector(":scope > .th-toggle") : null;
  if (!from) { if (!btn.hidden) btn.hidden = true; btn.dataset.key = ""; return; }
  const key = from.className + "|" + (from.getAttribute("aria-label") || "");
  if (btn.hidden) btn.hidden = false;
  if (btn.dataset.key !== key) {
    btn.dataset.key = key;
    btn.innerHTML = from.innerHTML;
    btn.classList.toggle("disabled", from.classList.contains("disabled"));
    btn.title = from.title;
    btn.setAttribute("aria-label", from.getAttribute("aria-label") || "");
  }
}
/* The Sessions and Talks lists and the Me schedule: say in the bar (`box`)
   which day and time the
   list is at, and keep the leading day and time rows above the list's start.
   A time row hands over to the bar once it has scrolled out at the list's
   top edge, and its day goes with it: the bar never repeats a row that is
   still on screen, and its day and time never disagree. */
function updateBarDayTime(scope, box) {
  const heads = [...scope.querySelectorAll(":scope > .date-header, :scope > .time-header")];
  if (!heads.length) { setBarDayTime(box, null, null); return; }
  const top = scope.getBoundingClientRect().top + scope.clientTop;
  const rects = heads.map(h => h.getBoundingClientRect());
  const tops = rects.map(r => r.top);
  const lead = heads[0].classList.contains("date-header") ? heads[0] : null;
  let first = lead ? lead.nextElementSibling : null;
  if (first && first.classList.contains("time-header")) first = first.nextElementSibling;
  const delta = (lead && first) ? first.getBoundingClientRect().top - tops[0] : null;
  const dateH = lead ? lead.getBoundingClientRect().height : 0;

  let day = null, time = null, lastDay = null, timesDay = null;
  heads.forEach((h, i) => {
    if (h.classList.contains("date-header")) {
      lastDay = h;
      if (!day) day = h;
    } else if (!time || rects[i].bottom <= top + 1) {
      time = h; timesDay = lastDay;
    }
  });
  if (timesDay) day = timesDay;
  // Me has its notes and settings after the schedule: once the schedule has
  // scrolled out at the top, the bar has no day and time to give.
  const after = scope.querySelector(":scope > .notes-section");
  if (after && after.getBoundingClientRect().top <= top + 1) day = time = null;

  // Where a day row's rule ran, from the top bar's lower edge: the list, like
  // a session's or talk's own view, starts there.
  if (dateH) document.documentElement.style.setProperty("--day-rule", (3 + dateH / 2 - 0.5) + "px");
  if (delta != null && Math.abs(delta - (scope._leadPull || 0)) > 0.75) {
    scope._leadPull = delta;
    scope.style.setProperty("--lead-pull", (-delta) + "px");
  }
  scope.style.scrollPaddingTop = "0px";
  for (const h of heads) {
    if (h.classList.contains("stuck") || h.classList.contains("passed"))
      h.classList.remove("stuck", "passed");
  }
  setBarDayTime(box, day, time);
}

function updateStickyHeaders(scope) {
  if (!scope) return;
  const box = barDayTimeBox(scope);
  if (box) {
    if (barShowsDayTime(scope)) { updateBarDayTime(scope, box); return; }
    setBarDayTime(box, null, null);
    scope.style.removeProperty("--lead-pull");
    scope._leadPull = 0;
  }
  // The rows are the list's own children, or in Find those of its results.
  const dates = [...scope.querySelectorAll(
    ":scope > .date-header, :scope > #search-results > .date-header")];
  const times = [...scope.querySelectorAll(
    ":scope > .time-header, :scope > #search-results > .time-header")];
  if (!dates.length && !times.length) {
    scope.style.removeProperty("scroll-padding-top");
    return;
  }
  // Read everything first, then write.
  const top = scope.getBoundingClientRect().top + scope.clientTop;
  // A sticky offset counts from inside the list's top padding.
  const padTop = parseFloat(getComputedStyle(scope).paddingTop) || 0;
  // Where the rows stick, from the list's top edge: the day row 3 px down,
  // or in Find 4 px under the search box, which stays at the top itself (its
  // own box ends 10 px under the input, and the day row sits in that room);
  // the time row 2 px under the day row, the gap the two have in their own
  // places.
  const search = scope.querySelector(":scope > .search-controls");
  const DATE_TOP = search ? search.getBoundingClientRect().bottom - top - 6 : 3;
  const dateH = dates.length ? dates[0].getBoundingClientRect().height : 0;
  const timeH = times.length ? times[0].getBoundingClientRect().height : 0;
  const dayTimeGap = parseFloat(getComputedStyle(document.documentElement)
    .getPropertyValue("--g-gap-date-time"));
  const timeTop = dates.length
    ? DATE_TOP + dateH + (isFinite(dayTimeGap) ? dayTimeGap : 2) : DATE_TOP;
  const zone = top + (times.length ? timeTop + timeH : DATE_TOP + dateH) + 3;
  const dTops = dates.map(h => h.getBoundingClientRect().top);
  const tTops = times.map(h => h.getBoundingClientRect().top);
  const bg = getComputedStyle(scope).backgroundColor;

  scope.style.setProperty("--stuck-date-top", (DATE_TOP - padTop) + "px");
  // Where a day row's rule runs, from the list's top edge: the row's middle.
  // A session's or talk's own view starts its head card there.
  if (!search && dates.length)
    document.documentElement.style.setProperty("--day-rule", (DATE_TOP + dateH / 2 - 0.5) + "px");
  scope.style.setProperty("--stuck-date-h", (timeTop - padTop) + "px");
  scope.style.setProperty("--stuck-cover", search ? "4px" : "12px");
  if (bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent") {
    scope.style.setProperty("--stuck-bg", bg);
  } else {
    scope.style.removeProperty("--stuck-bg");
  }
  // Something brought into view from the keyboard stops below the rows.
  scope.style.scrollPaddingTop = Math.ceil(zone - top + 2) + "px";
  // The rows at the top are a run from the first; each is covered by those
  // after it. All but the last STUCK_KEEP of each kind are marked .passed
  // (see the stylesheet): the last one is what shows, the few before it are
  // what a scroll back up uncovers before this runs again.
  const hold = (hs, tops) => {
    let last = -1;
    for (let i = 0; i < hs.length; i++) if (tops[i] < zone) last = i;
    hs.forEach((h, i) => {
      h.classList.toggle("stuck", tops[i] < zone);
      h.classList.toggle("passed", i <= last - STUCK_KEEP);
    });
  };
  hold(dates, dTops);
  hold(times, tTops);
}

/* Set `el`'s text to `full`, but fall back to `short` if `full` can't fit on
   a single line at the current width/zoom. Measured by temporarily forcing
   nowrap and comparing scrollWidth to clientWidth — so "would this wrap?" is
   answered without line-height math. Used so "My Schedule" collapses to "Me"
   at high zoom (or narrow widths) instead of breaking onto two lines. */
function fitTitle(el, full, short) {
  if (!el) return;
  el.textContent = full;
  const prevWS = el.style.whiteSpace;
  el.style.whiteSpace = "nowrap";
  const overflows = el.scrollWidth > el.clientWidth + 1;
  el.style.whiteSpace = prevWS;
  if (overflows) el.textContent = short;
}

/* Both lists' sticky rows: the left column's, and on a wide screen the Me
   pane's (each reads only its own list's rows). */
function updateStickyAll() {
  updateStickyHeaders($("#content"));
  if (isWide()) updateStickyHeaders($("#me-content"));
}

/* =============================================================== */
/* types panel                                                      */
/* =============================================================== */

function refreshTypesPanel() {
  const panel = $("#types-panel");
  if (!panel) return;
  // Rebuild rows for the current tab.
  panel.innerHTML = "";
  const entries = typesForTab(state.activeTab);
  for (const { color: c, count } of entries) {
    const off = state.hiddenTypes.includes(c);
    const row = el("label", { class: `types-row${off ? " off" : ""}` });
    row.appendChild(el("span", { class: `swatch`,
      style: `background: var(--c-${c}-fg); border-color: var(--c-${c}-fg);` }));
    row.appendChild(el("span", { class: "label" },
      labelForType(c, state.activeTab)));
    row.appendChild(el("span", { class: "count" }, String(count)));
    const cb = el("input", { type: "checkbox" });
    cb.checked = !off;
    cb.addEventListener("change", () => {
      const set = new Set(state.hiddenTypes);
      if (cb.checked) set.delete(c); else set.add(c);
      state.hiddenTypes = [...set];
      saveState();
      // Hiding/showing a type reshuffles the list; keep the user's place.
      rerenderPreservingAnchor();
    });
    row.appendChild(cb);
    panel.appendChild(row);
  }
  panel.classList.toggle("open", !!state.typesPanelOpen);
  // "Types": lit while a type of this page is turned off.
  setBarButton("#types-toggle", entries.some(t => state.hiddenTypes.includes(t.color)));
}

function toggleTypesPanel(force) {
  state.typesPanelOpen = (typeof force === "boolean")
    ? force : !state.typesPanelOpen;
  saveState();
  refreshTypesPanel();
}



/* True when we're on a wide screen showing the two-pane layout. The match
   condition is templated from WIDE_QUERY in the Python builder, the same
   string used by the stylesheet's media queries, so JS and CSS can never
   disagree about what "wide" means. */
function isWide() {
  return window.matchMedia("__WIDE_QUERY__").matches;
}

/* The top-of-stack view string for the currently active (left) tab.
   Used by drawMeConnectors to tell whether #content is showing Me. */
function currentTopView() {
  const stack = state.tabStacks[state.activeTab];
  const top = stack && stack[stack.length - 1];
  return top ? top.view : "";
}

/* Render the permanently-affixed right-hand Me pane (wide screens only).
   Reuses renderMe() — the very same renderer the Me tab uses — into the
   pane's own scroll container, then draws the connector tree scoped to
   that container. The pane has its own Copy/Paste buttons in its header
   (the left top bar's extras only appear when the LEFT pane is on Me,
   which never happens on wide screens). No-op on narrow screens, where
   the pane is display:none and Me is a normal bottom tab. */
/* Render the permanently-affixed right-hand Me pane (wide screens only).
   Reuses renderMe() — the very same renderer the Me tab uses — into the
   pane's own scroll container, then draws the connector tree scoped to
   that container. A small Copy/Paste sync toolbar is prepended to the
   pane content (the pane has no separate header; its only chrome is the
   bottom Me tab button). No-op on narrow screens, where the pane is
   display:none and Me is a normal bottom tab. */
/* Apply the persisted text-size multiplier. state.fontScale is a plain
   number (1 = default); we clamp it to [FS_MIN, FS_MAX] and write it to the
   --fs CSS variable on the root. Every font-size in the stylesheet is
   expressed as calc(<px> * var(--fs)), so this scales TEXT ONLY — box
   geometry (padding, heights, gaps) and therefore the connector-tree and
   scroll math are untouched. At --fs:1 the rendering is identical to the
   unscaled design. Returns the clamped value actually applied. */
function applyFontScale() {
  let f = state.fontScale;
  if (typeof f !== "number" || !isFinite(f)) f = 1;
  f = Math.max(FS_MIN, Math.min(FS_MAX, f));
  document.documentElement.style.setProperty("--fs", f);
  fitTextMetrics();
  return f;
}

/* Find the scrollable ancestor that actually moves `node`. On wide screens
   the Me pane (#me-content) and left column (#content) are their own
   overflow scrollers; on narrow screens neither scrolls internally and the
   window scrolls instead. Rather than guess by id (which is layout-
   dependent), we walk up and pick the first ancestor that is genuinely
   scrollable right now — overflow-y auto/scroll AND content taller than the
   box — falling back to the window. Returns read/scrollBy helpers so the
   caller doesn't care which it is. */
function scrollParentOf(node) {
  let n = node ? node.parentElement : null;
  while (n && n !== document.body && n !== document.documentElement) {
    const oy = getComputedStyle(n).overflowY;
    if ((oy === "auto" || oy === "scroll") && n.scrollHeight > n.clientHeight + 1) {
      return { top: () => n.scrollTop, by: (dy) => { n.scrollTop += dy; } };
    }
    n = n.parentElement;
  }
  // Narrow layout / page flow: the window scrolls.
  return {
    top: () => window.scrollY || window.pageYOffset || 0,
    by: (dy) => window.scrollBy(0, dy),
  };
}

/* Redraw every connector overlay after a text-size change. --fs is pure CSS,
   so the text reflows on its own; only the absolutely-positioned connector
   SVGs (which are measured against live geometry) need repainting.

   stepFontScale draws them once itself, in the step that changes the size, so
   that the first frame shown at the new size has them in place. What is here
   comes after that and catches what was not settled yet (a late reflow, a
   windowed list laid out again): a draw on the settled layout via the same
   double-rAF the render path uses, then a short deferred one. These two alone
   are not enough: until the first of them runs, the old lines stand over the
   new layout, for a quarter of a second on a slow phone.

   We call ALL THREE left-context drawers (each is a no-op when its view
   isn't showing) plus the wide-screen right pane — matching the render path
   exactly. The earlier version only handled Me + session-detail, so the
   Sessions-list inline-expansion elbows in the OTHER pane weren't redrawn on
   a zoom change (the "other pane sometimes draws weird in two-pane mode"
   bug). Calling all of them unconditionally fixes that. */
function redrawAllConnectors() {
  drawMeConnectors();              // Me schedule in #content (no-op unless active)
  drawSessionDetailConnectors();   // session-detail elbows (self-guards)
  drawSessionListConnectors();     // Sessions-list inline expansion (self-guards)
  if (isWide()) { const p = $("#me-content"); if (p) drawMeConnectors(p); }  // right pane
}
function redrawConnectorsForFontScale() {
  // Settled-layout draw (two frames, matching render()).
  requestAnimationFrame(() => {
    requestAnimationFrame(redrawAllConnectors);
  });
  // Catch any late reflow (web-font swap, scrollbar appearing) a beat later.
  // drawMeConnectors clears its prior overlay first, so a redundant pass just
  // repaints identical pixels — no flicker.
  setTimeout(redrawAllConnectors, 220);
}

/* Nudge the text size by `dir` (+1 / -1) FS_STEP increments, clamped to
   range, then keep the clicked button visually anchored: growing the text
   pushes everything above the control taller, which would otherwise slide
   the button out from under the pointer. We record the button's viewport
   position before the change and scroll its container by the delta after, so
   it stays put. `btn` is the element that was clicked (one of possibly two
   copies of the control — left pane and right pane on wide screens). Rounded
   to one decimal so repeated steps don't accumulate float drift. */
function stepFontScale(dir, btn) {
  const cur = (typeof state.fontScale === "number" && isFinite(state.fontScale))
                ? state.fontScale : 1;
  const next = Math.max(FS_MIN, Math.min(FS_MAX,
                 Math.round((cur + dir * FS_STEP) * 10) / 10));
  if (next === state.fontScale) return;   // already at the rail

  // Anchor: where is the clicked button right now (viewport-relative)?
  // Button-anchoring keeps the tapped +/- control steady under the finger —
  // it lives in the Me area (the Me tab on narrow, the right pane on wide),
  // so this governs whichever scroller the button itself sits in.
  const anchor = btn || null;
  const scroller = anchor ? scrollParentOf(anchor) : null;
  const beforeTop = anchor ? anchor.getBoundingClientRect().top : 0;

  // Separately, when the LEFT column is showing a non-Me list (only possible
  // in two-pane mode — Sessions/Talks/Search on the left while the Me pane
  // holds the font control on the right), pin that list on its nearest
  // session/talk bubble across the reflow. The button anchor above can't do
  // that: it tracks an element in the OTHER pane. (On the Me tab itself the
  // visible list IS the Me schedule the button lives in, so button anchoring
  // already covers it and we deliberately skip the bubble anchor.)
  const leftAnchor = (state.activeTab !== "me") ? captureListAnchor() : null;

  state.fontScale = next;
  applyFontScale();
  saveState();
  updateFontScaleControl();
  redrawConnectorsForFontScale();
  fitBottomControls();   // text width changed; the "Filter:" label may need to drop/return
  // Re-evaluate the adaptive titles and the date/time bar at the new zoom:
  // "My Schedule" may need to collapse to "Me", and the indicator date may
  // need shortening if the bar now wraps.
  if (state.activeTab === "me" && currentTopView() === "list") {
    fitTitle($("#page-title"), "My Schedule", "Me");
  }
  fitTitle($(".me-pane-title"), "My Schedule", "Me");
  updateStickyAll();
  // Author-name abbreviation in talk bylines is width/zoom dependent; the
  // --fs reflow above can change whether a byline fits, so re-evaluate them.
  refitAllBylines();
  // A notes box is as tall as its text, in px, so it is fitted again.
  document.querySelectorAll(".notes-section textarea").forEach(_autosizeNotes);
  // The connectors, now: they measure the layout as it stands at the new size
  // (measuring forces it), so no frame is shown with the old lines over the
  // new layout. Before the button is anchored, as they can move rows.
  redrawAllConnectors();

  // Reading getBoundingClientRect forces a synchronous layout, so the new
  // position reflects the reflowed text in this same tick — no rAF needed.
  if (anchor && scroller) {
    const afterTop = anchor.getBoundingClientRect().top;
    const delta = afterTop - beforeTop;
    if (delta) scroller.by(delta);
  }
  // Re-pin the left list (non-Me tabs) on the same bubble after the reflow.
  if (leftAnchor) restoreListAnchor(leftAnchor);
}

/* Reflect the current scale on EVERY copy of the control (the left pane and
   the wide-screen right pane can each hold one): update the percentage
   readout and disable whichever step button sits at its rail. No-op if no
   control is in the DOM (it's rebuilt on each Me render). */
function updateFontScaleControl() {
  const f = (typeof state.fontScale === "number" && isFinite(state.fontScale))
              ? state.fontScale : 1;
  for (const wrap of document.querySelectorAll(".fs-control")) {
    const pct = wrap.querySelector(".fs-pct");
    if (pct) pct.textContent = Math.round(f * 100) + "%";
    const dec = wrap.querySelector(".fs-dec");
    const inc = wrap.querySelector(".fs-inc");
    if (dec) dec.disabled = f <= FS_MIN + 1e-9;
    if (inc) inc.disabled = f >= FS_MAX - 1e-9;
  }
}

/* Add the text-size stepper to the Me page's settings, above its row of
   buttons: zoom-out / "130%" / zoom-in magnifier buttons. Lives inside the Me
   content, so it renders identically on wide and narrow layouts. Each step
   button passes itself to stepFontScale so the click can be scroll-anchored
   to the control the user actually touched. */
function appendTextSizeControl(sec) {
  // Magnifying-glass zoom icons (lens + handle, with − / + inside the lens).
  // currentColor so they inherit the button's text color, including the
  // active/disabled states.
  const zoomIcon = (sign) => {
    const bar = sign === "in"
      ? `<line x1="9" y1="6.5" x2="9" y2="11.5"/><line x1="6.5" y1="9" x2="11.5" y2="9"/>`  // plus
      : `<line x1="6.5" y1="9" x2="11.5" y2="9"/>`;                                          // minus
    return `<svg viewBox="0 0 24 24" width="22" height="22" fill="none"
       stroke="currentColor" stroke-width="2" stroke-linecap="round"
       aria-hidden="true">
      <circle cx="9" cy="9" r="6.5"/>
      <line x1="14" y1="14" x2="20.5" y2="20.5"/>
      ${bar}
    </svg>`;
  };

  const row = el("div", { class: "fs-control" });
  row.appendChild(el("button", {
    class: "fs-btn fs-dec", type: "button",
    "aria-label": "Decrease text size",
    html: zoomIcon("out"),
    onclick: (e) => stepFontScale(-1, e.currentTarget),
  }));
  row.appendChild(el("span", { class: "fs-pct", "aria-live": "polite" }, "100%"));
  row.appendChild(el("button", {
    class: "fs-btn fs-inc", type: "button",
    "aria-label": "Increase text size",
    html: zoomIcon("in"),
    onclick: (e) => stepFontScale(1, e.currentTarget),
  }));
  sec.appendChild(row);
}

/* Apply the persisted Me-pane width to the layout. state.meWidth is a
   pixel value (or null = "use the default, one third of the viewport").
   We clamp to a sensible range so the pane can't be dragged to a useless
   sliver or swallow the whole screen, then write --me-w on <html>. The
   clamp is viewport-relative, so this is also called on breakpoint
   crossings and after import to re-fit a width saved on a wider/narrower
   screen. No-op effect on narrow screens (the var is unused there). */
function ME_MIN() { return 280; }                       // px floor
function ME_MAX() { return Math.round(window.innerWidth * 0.6); } // px ceiling
function applyMeWidth() {
  const root = document.documentElement;
  let w = state.meWidth;
  if (typeof w !== "number" || !isFinite(w)) {
    // Default: one third of the viewport. Use a concrete px value so the
    // resizer math (which works in px) starts from the rendered width.
    w = Math.round(window.innerWidth / 3);
  }
  w = Math.max(ME_MIN(), Math.min(ME_MAX(), w));
  root.style.setProperty("--me-w", w + "px");
  return w;
}

/* Wire the drag-to-resize divider on the Me pane's left edge. Dragging
   left widens the pane (it's anchored to the right), dragging right
   narrows it. The width updates live via --me-w; on release we persist
   it to state (and thus into the sync code) and redraw the connector
   tree against the pane's new width. Pointer events cover mouse, touch,
   and pen. No-op until the divider exists; harmless on narrow screens
   (the divider is display:none with the pane). */
function initMeResize() {
  const grip = $("#me-resizer");
  if (!grip) return;
  let dragging = false;
  let pendingW = null;
  let rafScheduled = false;

  // Flushes the latest pending width to the CSS variable on the next frame.
  // pointermove can fire faster than the display refresh; without coalescing,
  // every event causes its own style write and the browser does redundant
  // layout work. Coalescing collapses all writes between paints into one,
  // which combined with content-visibility:auto on bubbles during the drag
  // (see body.me-resizing .bubble in the stylesheet) keeps the drag smooth
  // even with hundreds of bubbles scheduled.
  const flush = () => {
    rafScheduled = false;
    if (pendingW == null) return;
    document.documentElement.style.setProperty("--me-w", pendingW + "px");
    state.meWidth = pendingW;   // provisional; persisted on release
    pendingW = null;
  };

  const onMove = (e) => {
    if (!dragging) return;
    // Pane is right-anchored: its width is (viewport right edge − pointerX).
    pendingW = Math.max(ME_MIN(), Math.min(ME_MAX(),
      Math.round(window.innerWidth - e.clientX)));
    if (!rafScheduled) {
      rafScheduled = true;
      requestAnimationFrame(flush);
    }
    if (e.cancelable) e.preventDefault();
  };
  const onUp = () => {
    if (!dragging) return;
    dragging = false;
    // Flush any pending width immediately so the final position is committed
    // before we remove the .me-resizing optimization class (which otherwise
    // would re-layout off-screen bubbles at a width that's about to change).
    if (pendingW != null) flush();
    document.body.classList.remove("me-resizing");
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    window.removeEventListener("pointercancel", onUp);
    // Persist the final width (into local storage AND the sync payload)
    // and redraw the connector tree for the new geometry.
    applyMeWidth();
    saveState();
    const pane = $("#me-content");
    if (pane) drawMeConnectors(pane);
    // Both panes' bubble widths shift when the divider moves (the Me pane
    // grows while #content shrinks, or vice versa), so re-evaluate author-name
    // abbreviation across all talk bubbles.
    refitAllBylines();
  };

  grip.addEventListener("pointerdown", (e) => {
    if (!isWide()) return;        // divider is hidden on narrow anyway
    dragging = true;
    document.body.classList.add("me-resizing");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    if (e.cancelable) e.preventDefault();
  });

  // Double-click the divider to reset to the default (1/3 viewport).
  grip.addEventListener("dblclick", () => {
    state.meWidth = null;
    applyMeWidth();
    saveState();
    const pane = $("#me-content");
    if (pane) drawMeConnectors(pane);
    refitAllBylines();   // pane width jumped back to default; re-evaluate
  });
}

/* The Me pane scrolls independently of the window (it's an overflow-y
   container), so its scroll-position indicator must update on the pane's
   OWN scroll events, not the window's. Wire that here. No-op if the pane
   is absent; harmless on narrow screens (the pane never scrolls there
   because it's display:none, and the indicator is hidden). */
function initMePaneScroll() {
  const pane = $("#me-content");
  if (!pane) return;
  pane.addEventListener("scroll", () => {
    updateStickyHeaders(pane);
    winSchedule();
  }, { passive: true });
}

/* Render the permanently-affixed right-hand Me pane (wide screens only).
   Reuses renderMe() — the very same renderer the Me tab uses — into the
   pane's own scroll container, then draws the connector tree scoped to
   that container. The pane has a top header ("My Schedule" + Copy/Paste
   sync buttons) and a bottom Me tab button as its chrome. No-op on narrow
   screens, where the pane is display:none and Me is a normal bottom tab. */
function renderMePane() {
  const pane = $("#me-content");
  if (!pane) return;
  if (!isWide()) {
    disconnectBylineObservers(pane); winDrop("me-content"); pane.innerHTML = "";
    return;
  }

  // Export/Import sync controls live in the pane header. Rebuilt each render
  // so they stay wired after DOM swaps. Same builder the Me tab's top-bar
  // extras use (appendSyncControls).
  // Collapse the pane title to "Me" if "My Schedule" can't fit on one line
  // (high zoom, or the pane dragged narrow) rather than wrapping.
  fitTitle($(".me-pane-title"), "My Schedule", "Me");
  const extra = $("#me-pane-extra");
  if (extra) {
    extra.innerHTML = "";
    appendSyncControls(extra);
  }

  // Preserve the pane's scroll position across this rebuild. Replacing
  // innerHTML resets scrollTop to 0, so without this the pane would jump
  // to the top every time render() runs — including the once-a-minute
  // "Now" refresh fired from the left pane's list view. That jump also
  // made the connector tree appear to "move" relative to what the user
  // was looking at. We capture the nearest session/talk bubble (robust to
  // the schedule changing height — past items dropping off, filters, text
  // resize) and re-pin it after the rebuild; the absolute scrollTop is kept
  // as a fallback for when the pane has no bubble in view (empty schedule).
  const prevScroll = pane.scrollTop;
  const prevAnchor = captureListAnchor(pane);
  const restorePane = () => {
    if (!(prevAnchor && restoreListAnchor(prevAnchor, pane))) {
      pane.scrollTop = prevScroll;
    }
  };

  disconnectBylineObservers(pane);
  winDrop("me-content");
  pane.innerHTML = "";
  // A long schedule is drawn a screenful at a time, around where it stood.
  _winPaneAnchor = prevAnchor;
  try { renderMe(pane); } finally { _winPaneAnchor = null; }
  // Restore the scroll position before measuring anything that depends on
  // it (indicator + connectors are scroll-position-aware).
  restorePane();
  // The pane's sticky rows depend on the freshly-rendered headers.
  updateStickyHeaders(pane);
  // Connector tree, scoped to the pane's own container: drawn now, so that
  // the first frame shown has it (see render()), and again once the pane
  // has had a chance to lay out (two RAFs, matching render()).
  drawMeConnectors(pane);
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      // Re-assert scroll in case layout shifted it during the rebuild
      // (e.g. content got shorter), then draw against the settled layout.
      restorePane();
      drawMeConnectors(pane);
      updateStickyHeaders(pane);
    });
  });

  // The connector geometry is measured against the live layout. The main
  // cause of misaligned spines/fade-chips — the first .date-header losing
  // its :first-child margin (and shifting content 10px) when the overlay
  // SVG was inserted ahead of it — is fixed in CSS (see the
  // "#me-connectors + .date-header" rule). As cheap insurance against any
  // OTHER late reflow (web-font swap, a scrollbar appearing), redraw once
  // more shortly after, but only if the content height actually changed.
  scheduleMeConnectorSettle(pane, prevScroll);
  winSchedule();   // a windowed schedule: the rows for where the pane stands
}

/* One deferred redraw of the Me-pane connector overlay, fired only if the
   pane's content height changed after the initial draw (i.e. something
   reflowed late). drawMeConnectors removes any prior overlay first, so if
   nothing moved this is a no-op that paints identical pixels — no flicker.
   Preserves scroll position across the redraw. */
function scheduleMeConnectorSettle(pane, prevScroll) {
  const h0 = pane.scrollHeight;
  setTimeout(() => {
    const p = $("#me-content");
    if (!p || !isWide()) return;
    if (p.scrollHeight === h0) return;   // layout was already stable
    const sc = p.scrollTop;
    drawMeConnectors(p);
    p.scrollTop = (typeof prevScroll === "number") ? prevScroll : sc;
  }, 200);
}

/* =============================================================== */
/* venue map                                                        */
/* =============================================================== */

/* The mapped floors (DATA.maps; see "Venue maps" in CONFERENCE_JSON.md), one
   per building floor: { building, floor, box: [x0, y0, x1, y1], areas }, and
   where the curator gave them the shorter names building_short, floor_short. An
   area has a kind and, usually, an outline (points, holes); a room also lists
   the program location strings it serves (locs), and anything that carries a
   label or an icon says where it goes (c) and how much space is there (r, hw).
   Empty when the conference has no map: nothing below then shows up at all. */
const MAPS = Array.isArray(DATA.maps) ? DATA.maps : [];

/* location string -> { mi: floor index, areas: [indexes of its rooms there] } */
const MAP_LOC = (() => {
  const out = Object.create(null);
  MAPS.forEach((m, mi) => (m.areas || []).forEach((a, ai) => {
    for (const loc of (a.locs || [])) {
      const e = out[loc] || (out[loc] = { mi, areas: [] });
      if (e.mi === mi) e.areas.push(ai);
    }
  }));
  return out;
})();

/* The camera of the map on screen: which floor, where its centre is, and how
   far it is zoomed in (1 = the whole floor fits). Kept so that picking another
   room, or a redraw, does not throw the view away; opening a map from a detail
   page, or changing floor, starts fitted again. */
let _mapCam = null;
let _mapSlide = null;         // "up" / "down": how the next floor drawn arrives
/* The map on screen, for the +, − and 0 keys and for tidying up after it. */
let _mapCtl = null;
/* The last tap on a map, to tell a double tap (zoom in) from two taps. */
let _mapLastTap = null;

const MAP_MAX_ZOOM = 12;
const MAP_DRAW_ORDER = { hall: 0, room: 1, restroom: 2, stairs: 3, elevator: 3, escalator: 3, entrance: 4 };
/* Icons, drawn in a 16-unit box around the origin and kept at 16px on screen. */
const MAP_FIGURE_WOMAN = '<circle cx="0" cy="-6" r="1.7"/><path d="M-1.4-3.6h2.8l3.1 7.2h-2.7v4.2h-1.4v-4.2h-.8v4.2h-1.4v-4.2h-2.7z"/>';
const MAP_FIGURE_MAN = '<circle cx="0" cy="-6" r="1.7"/><path d="M-3-3.6h6v5.6h-1.3v5.8h-1.4v-5.2h-.6v5.2h-1.4v-5.8h-1.3z"/>';
const MAP_ICONS = {
  // A restroom shows the figure it is for; one the map does not say that of
  // shows the sign for a restroom for anyone: both figures, with a bar
  // between them.
  restroom:  '<g transform="translate(-3.6 0) scale(.75)">' + MAP_FIGURE_WOMAN + '</g>'
           + '<rect x=".55" y="-6" width="1" height="12"/>'
           + '<g transform="translate(4.65 0) scale(.75)">' + MAP_FIGURE_MAN + '</g>',
  women:     MAP_FIGURE_WOMAN,
  men:       MAP_FIGURE_MAN,
  elevator:  '<rect class="ln" x="-5.5" y="-7" width="11" height="14" rx="1.5"/><path d="M0-4.6l2.8 3.2h-5.6zM0 4.6l2.8-3.2h-5.6z"/>',
  entrance:  '<circle class="dot" cx="0" cy="0" r="8"/><path class="arrow" d="M-3.6 0h6.6M0.4-2.8l2.8 2.8-2.8 2.8"/>',
};

/* How far apart the step lines of stairs and escalators are, in pixels with
   the whole floor on screen. They are part of the map, so they spread as it
   is zoomed in. The same for every staircase of every venue. */
const MAP_STEP_PX = 3.5;

/* An arrow along a staircase or an escalator that leads to another floor on
   the map. Its line and head are sized by the arrow's width, which is the
   run's (the builder's "w"): how thick the line is, and how long and how wide
   the head. The floor is named by its short name, once the arrow is `short`
   pixels long on screen; a floor that has only its full name is named once
   the arrow is `named` pixels long. */
const MAP_ARROW = { line: 0.09, head: 0.5, wide: 0.5, named: 30, short: 12 };

/* A name on two lines: broken at the space, or after the hyphen, nearest its
   middle. Null for a name with nowhere to break. */
function mapTwoLines(name) {
  // Each break is [index, characters dropped]: a space goes, a hyphen stays
  // at the end of the first line.
  const breaks = [];
  for (let i = 0; i < name.length; i++) {
    if (name[i] === " ") breaks.push([i, 1]);
    else if (name[i] === "-" && i > 0 && i < name.length - 1) breaks.push([i + 1, 0]);
  }
  if (!breaks.length) return null;
  const half = name.length / 2;
  const cut = breaks.reduce((b, c) => Math.abs(c[0] - half) < Math.abs(b[0] - half) ? c : b, breaks[0]);
  return [name.slice(0, cut[0]), name.slice(cut[0] + cut[1])];
}

/* How the steps of a staircase or escalator lie: across the direction of its
   longest side. Returns that frame and the outline's extent in it. */
function mapStepFrame(pts) {
  let best = -1, tx = 1, ty = 0;
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i], q = pts[(i + 1) % pts.length];
    const dx = q[0] - p[0], dy = q[1] - p[1], len = Math.hypot(dx, dy);
    if (len > best) { best = len; tx = dx / len; ty = dy / len; }
  }
  const nx = -ty, ny = tx;
  let a0 = Infinity, a1 = -Infinity, c0 = Infinity, c1 = -Infinity;
  for (const p of pts) {
    const a = p[0] * tx + p[1] * ty, c = p[0] * nx + p[1] * ny;
    a0 = Math.min(a0, a); a1 = Math.max(a1, a);
    c0 = Math.min(c0, c); c1 = Math.max(c1, c);
  }
  return { tx, ty, nx, ny, a0, c0, c1, len: a1 - a0 };
}

function mapFloorLabel(m) {
  return mapFloorLabels(m)[0];
}

/* What a floor is called, "<building> · <floor>", and the shorter forms of
   that the picker falls back on, in turn, where the whole of it does not
   fit: the building's name shortened step by step, then the floor's as well.
   The shorter names are the curator's (building_short, floor_short); without
   them there is the one form. */
function mapFloorLabels(m) {
  const forms = (name, shorter) => {
    const out = [name].concat(Array.isArray(shorter) ? shorter : []).filter(Boolean);
    return out.length ? out : [""];
  };
  const b = forms(m.building, m.building_short), f = forms(m.floor, m.floor_short);
  const join = (x, y) => [x, y].filter(Boolean).join(" · ") || "Map";
  return b.map(x => join(x, f[0])).concat(f.slice(1).map(y => join(b[b.length - 1], y)));
}

/* A location on a detail head: plain text or, when the venue map has the
   room, a link that opens the Map view with the room highlighted. (A bubble
   in a list names its room in plain text; the menu on its + has "Locate".) */
function locationNode(loc) {
  if (!MAP_LOC[loc]) return document.createTextNode(loc);
  return el("span", {
    class: "loc-link clickable",
    title: "Show on map",
    html: esc(loc),
    onclick: (e) => { e.stopPropagation(); openMap(loc); },
  });
}

/* Open the Map view on the floor that has `loc`, with its room(s) highlighted.
   It is one more step on the current tab's stack, so Back returns to wherever
   the link was tapped. */
function openMap(loc) {
  const hit = MAP_LOC[loc];
  if (!hit) return;
  const view = "map:" + hit.mi + ":" + loc;
  const stack = state.tabStacks[state.activeTab] || [];
  if (stack.length && stack[stack.length - 1].view === view) return;
  _mapCam = null;
  navigate(view);
}

/* A Map view is "map:<floor index>:<selection>"; this takes the part after
   "map:". The selection is a program location string, or "#<floor>:<area>" for
   a room picked on the map itself. */
function parseMapView(spec) {
  const ci = spec.indexOf(":");
  const mi = parseInt(ci < 0 ? spec : spec.slice(0, ci), 10);
  return { mi: isFinite(mi) ? mi : 0, sel: ci < 0 ? "" : spec.slice(ci + 1) };
}

/* What a selection stands for: { mi, areas } or null. */
function mapSelection(sel) {
  const hit = MAP_LOC[sel];
  if (hit) return { mi: hit.mi, areas: hit.areas };
  const m = /^#(\d+):(\d+)$/.exec(sel || "");
  if (m) {
    const mi = +m[1], ai = +m[2];
    const a = MAPS[mi] && MAPS[mi].areas && MAPS[mi].areas[ai];
    if (a && a.kind === "room") return { mi, areas: [ai] };
  }
  return null;
}

/* Change what the Map view on top of the stack shows (another floor, another
   room) without adding a step to Back. `redraw` rebuilds the page; picking a
   room on the map itself updates in place and passes false. */
function setMapView(mi, sel, redraw) {
  const stack = state.tabStacks[state.activeTab];
  const top = stack && stack[stack.length - 1];
  if (!top || !top.view.startsWith("map:")) return;
  if (redraw) snapshotScroll();
  top.view = "map:" + mi + ":" + sel;
  _replaceNav();
  saveState();
  if (redraw) render();
}

/* Let go of the map on screen (its resize observer) before the page is
   rebuilt. Called by render(). */
function disposeMap() {
  if (_mapCtl && _mapCtl.dispose) _mapCtl.dispose();
  _mapCtl = null;
}

/* The Map view: the building/floor picker, and under it the map, which
   takes the rest of the pane.

   The map is one SVG whose viewBox is the camera. Outlines scale with it;
   labels and icons are re-sized on every camera change so they stay the same
   size on screen, and a label is shown wherever it does not crowd another at
   the current zoom (the selected room's always shows). A drag pans, a pinch or
   the wheel zooms about the fingers or the cursor, a double tap zooms in, and
   the buttons in the corner zoom in, zoom out and show the whole floor again.
   A tap on a room selects it; one on an arrow along the stairs, or on the
   floor it names, goes to that floor. A swipe up or down pages between floors
   whenever the map has nowhere left to go that way (the whole floor is
   showing, the floor is no taller than the view, or the view is already at
   that edge of it): up to the next floor in the picker, down to the previous
   one. Where there is a mouse, two arrows beside the picker do the same. A
   column of marks at the side shows which floor of how many is on screen,
   when a floor arrives and during such a pull. Floors that share a frame
   (the builder lined them up) keep the zoom and the place from one to the
   next. */
function renderMapView(c, spec) {
  const parsed = parseMapView(spec);
  const mi = parsed.mi;
  let sel = parsed.sel;
  const m = MAPS[mi];
  if (!m) { c.appendChild(el("p", { class: "empty" }, "Map not available.")); return; }
  const areas = m.areas || [];
  const box = m.box || [0, 0, 1, 1];
  const bw = Math.max(1, box[2] - box[0]) * 1.08, bh = Math.max(1, box[3] - box[1]) * 1.08;
  const mid = [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2];

  const view = c.appendChild(el("div", { class: "map-view" }));

  // ---- building / floor picker ----
  const bar = el("div", { class: "map-bar" });
  const names = mapFloorLabels(m);
  const floorName = el("span", { class: "map-floor-name" }, names[0]);
  const floorBox = bar.appendChild(el("div", { class: "map-floor" }, [floorName]));
  // The longest form of the floor's name that the bar has room for.
  function fitName() {
    const room = floorName.clientWidth;
    if (names.length < 2 || !room) return;
    const cs = getComputedStyle(floorName);
    const text = names.find(t => textWidth(t, parseFloat(cs.fontSize) || 15, cs.fontWeight) <= room + 0.5)
      || names[names.length - 1];
    if (floorName.textContent !== text) floorName.textContent = text;
  }
  if (MAPS.length > 1) {
    floorBox.insertAdjacentHTML("beforeend",
      '<svg class="map-floor-open" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 5.5 8 10.5l5-5"/></svg>');
    const pick = el("select", { class: "map-pick", "aria-label": "Building and floor" });
    MAPS.forEach((x, i) => {
      const o = el("option", { value: String(i) }, mapFloorLabel(x));
      if (i === mi) o.selected = true;
      pick.appendChild(o);
    });
    pick.addEventListener("change", () => {
      _mapCam = null;
      setMapView(parseInt(pick.value, 10) || 0, sel, true);
    });
    floorBox.appendChild(pick);
    // Up goes upstairs: to the next floor in the picker, which lists a
    // building's floors from the lowest up.
    const pager = bar.appendChild(el("div", { class: "map-pager" }));
    for (const [to, d] of [[mi + 1, "M3.5 10.5 8 6l4.5 4.5"], [mi - 1, "M3.5 5.5 8 10l4.5-4.5"]]) {
      const there = MAPS[to];
      const label = there ? mapFloorLabel(there) : to > mi ? "No floor above" : "No floor below";
      const step = el("button", {
        class: "map-pager-btn", type: "button", title: label, "aria-label": label,
        html: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="' + d + '"/></svg>',
        onclick: (e) => { e.stopPropagation(); goFloor(to); },
      });
      step.disabled = !there;
      pager.appendChild(step);
    }
  }
  view.appendChild(bar);

  // ---- the map: outlines first, then everything drawn at a fixed size ----
  const stage = el("div", { class: "map-stage" });
  const mk = (tag, attrs) => {
    const n = document.createElementNS(SVG_NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  };
  const svg = mk("svg", { class: "map-svg", role: "img", "aria-label": mapFloorLabel(m) });
  if (_mapSlide) { svg.classList.add("map-in-" + _mapSlide); _mapSlide = null; }
  const ringPath = (r) => "M" + r.map(p => p[0] + " " + p[1]).join("L") + "Z";
  // A room no program location names: one the conference does not use.
  const unused = (a) => a.kind === "room" && !(a.locs && a.locs.length);
  // Those are drawn before the rooms in use, whose outlines they would
  // otherwise cut along a shared wall.
  const rank = (a) => (MAP_DRAW_ORDER[a.kind] || 0) - (unused(a) ? 0.5 : 0);
  const order = areas.map((a, i) => i).sort((p, q) => rank(areas[p]) - rank(areas[q]) || p - q);

  const shapes = {};          // area index -> its outline
  for (const ai of order) {
    const a = areas[ai];
    if (!Array.isArray(a.points)) continue;
    const p = mk("path", {
      d: ringPath(a.points) + (a.holes || []).map(ringPath).join(""),
      "fill-rule": "evenodd",
      class: "map-area map-" + a.kind + (unused(a) ? " unused" : ""),
    });
    if (a.kind === "room") p.setAttribute("data-area", String(ai));
    if (a.kind === "elevator" && a.to) p.setAttribute("data-lift", String(ai));
    svg.appendChild(p);
    shapes[ai] = p;
  }
  const marksStart = svg.appendChild(mk("g", {}));   // outlines go before this
  // The first outline of what is drawn over the rooms: restrooms, stairs and
  // the like, some of which stand inside a room.
  const overRooms = shapes[order.find(ai => shapes[ai]
    && (MAP_DRAW_ORDER[areas[ai].kind] || 0) > MAP_DRAW_ORDER.room)] || marksStart;

  const fs = (state && state.fontScale) || 1;
  const ruler = document.createElement("canvas").getContext("2d");
  const family = getComputedStyle(document.body).fontFamily || "sans-serif";
  const measured = {};
  const textWidth = (s, px, weight) => {
    const key = weight + "|" + px + "|" + s;
    if (!(key in measured)) {
      ruler.font = weight + " " + px + "px " + family;
      measured[key] = ruler.measureText(s).width;
    }
    return measured[key];
  };
  // The height of a capital letter, which is what a label's clearance is
  // reckoned in.
  const capHeight = (px, weight) => {
    const key = weight + "|" + px;
    if (!(key in measured)) {
      ruler.font = weight + " " + px + "px " + family;
      measured[key] = ruler.measureText("H").actualBoundingBoxAscent || px * 0.72;
    }
    return measured[key];
  };
  let hot = new Set();        // the selected areas on this floor
  const marks = [];           // { ai, node, place(k, u) }: k = px per map unit, u = 1 / k
  const labels = [];          // the names of rooms and hallways: see layLabels
  const icons = [];           // { spot, size }: the symbols a label keeps off
  // Rooms whose names differ only in the last word are sections of one hall.
  // Such a room, where its whole name does not fit inside it, shows that last
  // word, and one of them shows the hall's name over it (see layLabels).
  const stems = {};
  for (const a of areas) {
    const cut = a.kind === "room" && a.name ? a.name.lastIndexOf(" ") : -1;
    if (cut > 0) stems[a.name.slice(0, cut)] = (stems[a.name.slice(0, cut)] || 0) + 1;
  }

  for (const ai of order) {
    const a = areas[ai];
    const spot = a.c || a.at;
    if (!spot) continue;
    if (a.kind === "room" || (a.kind === "hall" && a.name)) {
      const name = a.name || "";
      const t = svg.appendChild(mk("text", { class: "map-label" }));
      const two = mapTwoLines(name);
      const cutAt = a.kind === "room" ? name.lastIndexOf(" ") : -1;
      const tail = cutAt > 0 && stems[name.slice(0, cutAt)] > 1 ? name.slice(cutAt + 1) : "";
      if (a.kind === "hall") t.classList.add("hall");
      if (unused(a)) t.classList.add("unused");
      // Laid out with the other labels (layLabels), so its mark only carries
      // the "hot" class.
      marks.push({ ai, node: t, place() {} });
      labels.push({ ai, a, t, name, two, tail, stem: tail ? name.slice(0, cutAt) : "",
                    spot, shown: "", next: null, unused: unused(a) });
    } else if ((a.kind === "stairs" || a.kind === "escalator") && Array.isArray(a.points)) {
      const fr = mapStepFrame(a.points);
      const clipId = "map-clip-" + mi + "-" + ai;
      const clip = svg.appendChild(mk("clipPath", { id: clipId }));
      clip.appendChild(mk("path", { d: ringPath(a.points) }));
      const steps = svg.appendChild(mk("path", { class: "map-steps", "clip-path": "url(#" + clipId + ")" }));
      let drawn = 0;
      marks.push({ ai, node: steps, place() {
        // The lines keep their place on the map, so they are laid out again
        // only when the size the floor is fitted to changes.
        const gap = MAP_STEP_PX / fitK();
        if (gap === drawn) return;
        drawn = gap;
        const at = (a, c) => (a * fr.tx + c * fr.nx).toFixed(2) + " " + (a * fr.ty + c * fr.ny).toFixed(2);
        const n = Math.floor(fr.len / gap);
        const first = fr.a0 + (fr.len - n * gap) / 2;
        let d = "";
        for (let i = 0; i <= n; i++) {
          const along = first + i * gap;
          if (along - fr.a0 < gap / 4 || fr.a0 + fr.len - along < gap / 4) continue;
          d += "M" + at(along, fr.c0) + "L" + at(along, fr.c1);
        }
        steps.setAttribute("d", d);
      } });
    } else if (MAP_ICONS[a.kind]) {
      const g = mk("g", { class: "map-icon map-icon-" + a.kind });
      g.innerHTML = (a.kind === "restroom" && MAP_ICONS[a.who]) || MAP_ICONS[a.kind];
      svg.appendChild(g);
      // A bare marker (an entrance, say) has no outline to fall back on, so
      // its icon always shows, with its name under it.
      const bare = !Array.isArray(a.points);
      let note = null;
      if (bare && a.name) {
        note = svg.appendChild(mk("text", { class: "map-note", x: String(spot[0]) }));
        note.textContent = a.name;
      }
      // An elevator that stops at other floors lists them when it is tapped
      // (openMenu). Zoomed out it is a small thing to hit, so a tap close to
      // its symbol counts as well.
      const hit = a.kind === "elevator" && a.to ? svg.appendChild(mk("circle", {
        class: "map-lift-hit", "data-lift": String(ai), cx: String(spot[0]), cy: String(spot[1]) })) : null;
      const icon = { spot, size: 1, note: note ? a.name : "" };
      icons.push(icon);
      marks.push({ ai, node: g, place(k, u) {
        // Icons are one size on screen, on every floor and at every zoom,
        // for as long as the outline one sits in has room for it: the 16px
        // it is drawn in, within the clear space around its spot. Zoomed
        // out past that, the icon shrinks with its outline and stays inside
        // it: it is never hidden.
        const fit = bare || !(a.r > 0) ? 1 : Math.min(1, 2 * a.r * k / 16);
        icon.size = fit;
        g.setAttribute("transform", "translate(" + spot[0] + " " + spot[1] + ") scale(" + u * fit + ")");
        if (hit) hit.setAttribute("r", Math.max(5, 9 * fit) * u);
        if (note) {
          note.setAttribute("y", spot[1] + 21 * u);
          note.setAttribute("font-size", 11 * fs * u);
          note.setAttribute("stroke-width", 3 * u);
        }
      } });
    }
  }
  // The arrows along stairs and escalators, each with the name of the floor
  // it leads to. The head starts where the run ends, past its last step.
  const ways = [];            // { tip, side, ux, uy, len, half, forms, brief, others, t, next }
  // What a floor's name is kept off besides other names: the stairs,
  // escalators and elevators that are not its own arrow's, so that it is
  // not read as theirs.
  const runBoxes = areas.filter(a => (a.kind === "stairs" || a.kind === "escalator" || a.kind === "elevator")
    && Array.isArray(a.points)).map(a => [
      Math.min(...a.points.map(p => p[0])), Math.min(...a.points.map(p => p[1])),
      Math.max(...a.points.map(p => p[0])), Math.max(...a.points.map(p => p[1]))]);
  // ... and, where there is somewhere else to put it, the rooms.
  const roomRings = areas.filter(a => a.kind === "room" && Array.isArray(a.points)).map(a => a.points);
  const inRing = (x, y, ring) => {
    let within = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [xi, yi] = ring[i], [xj, yj] = ring[j];
      if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) within = !within;
    }
    return within;
  };
  for (const w of m.arrows || []) {
    const dest = MAPS[w.to];
    if (!dest || !Array.isArray(w.p) || !Array.isArray(w.q) || !(w.w > 0)) continue;
    const len = Math.hypot(w.q[0] - w.p[0], w.q[1] - w.p[1]) || 1;
    const ux = (w.q[0] - w.p[0]) / len, uy = (w.q[1] - w.p[1]) / len;
    const long = MAP_ARROW.head * w.w, half = MAP_ARROW.wide * w.w / 2;
    const tip = [w.q[0] + ux * long, w.q[1] + uy * long];
    const at = (p) => p[0].toFixed(2) + " " + p[1].toFixed(2);
    const line = "M" + at(w.p) + "L" + at(w.q);
    const g = svg.appendChild(mk("g", { class: "map-arrow", "data-to": String(w.to) }));
    g.appendChild(mk("title", {})).textContent = "Go to " + mapFloorLabel(dest);
    g.appendChild(mk("path", { class: "hit", d: line + "L" + at(tip), "stroke-width": w.w }));
    g.appendChild(mk("path", { class: "ln", d: line, "stroke-width": MAP_ARROW.line * w.w }));
    g.appendChild(mk("path", { class: "hd", d: "M" + at(tip)
      + "L" + at([w.q[0] - uy * half, w.q[1] + ux * half])
      + "L" + at([w.q[0] + uy * half, w.q[1] - ux * half]) + "Z" }));
    // A floor goes by its short names here, the longest first, and by its
    // full name only when it has none. The floor's own name is enough within
    // a building; a floor of another building has that building's as well.
    const shorts = (Array.isArray(dest.floor_short) ? dest.floor_short : []).filter(Boolean);
    const labels = mapFloorLabels(dest);
    const names = dest.building !== m.building || !dest.floor ? [labels[labels.length - 1]]
      : shorts.length ? shorts : [dest.floor];
    const brief = dest.building === m.building ? shorts.length > 0 : labels.length > 1;
    // Each name on two lines where it breaks into two worth having, which
    // keeps it narrow, and then on one.
    const forms = [];       // each a list of lines
    for (const name of names) {
      const parts = name.split(" · ");
      const two = parts.length === 2 ? parts : mapTwoLines(name);
      if (two && Math.min(two[0].length, two[1].length) >= 3) forms.push(two);
      forms.push([name]);
    }
    const t = svg.appendChild(mk("text", { class: "map-way-name", "data-to": String(w.to) }));
    const mx = (w.p[0] + w.q[0]) / 2, my = (w.p[1] + w.q[1]) / 2, near = w.w / 2;
    const others = runBoxes.filter(b => !(mx > b[0] - near && mx < b[2] + near && my > b[1] - near && my < b[3] + near));
    ways.push({ tip, side: [w.q[0] + ux * long / 2, w.q[1] + uy * long / 2], ux, uy,
                len: len + long, half, forms, brief, others, t, next: null });
  }
  stage.appendChild(svg);

  /* Decide which labels show, and in which form: the whole name on one line
     ("1") or on two ("2"); for a section of a hall, its last word alone
     ("t"), or that word with the hall's name on a line above it ("s"). A
     label that fits inside its room is preferred, but one that does not may
     run past it. What a label may not do is crowd another: every label keeps
     clear of the others, and of the symbols, by 61% of the height of its
     capitals.

     The selected room's label comes first and always shows its whole name;
     the others give way to it. After it come the labels that fit their
     rooms, then the rest from the largest room down. Then a hall whose
     sections all show only their last word gets its name once, over one of
     them, so that the map still says which hall they are. Last of all, and
     smaller, come the rooms the conference does not use. They are named only
     once every label above has found its place: a room nobody is looking
     for is not named while one the conference uses goes without.

     Before those come the names of the floors the arrows along the stairs
     lead to. Each goes past its arrow's tip or, where that is off the map,
     taken, or over another staircase, to one side of the head, and off the
     rooms if one of those places is. The name is the floor's short one,
     set on two lines where it can be; where that has no place, the floor's
     still shorter names are tried in turn. A small arrow's name keeps off
     the rooms altogether. An arrow too small on screen to make out has no
     name. */
  function layLabels(k, u) {
    // What is placed: { box: [x0, y0, x1, y1] in px, L: its label, if it is
    // one, hall: true for a hall's name over a row of last words }
    const taken = [];
    // A form laid out: its lines, and the box each takes, from the top of
    // its capitals to its baseline.
    const lay = (L, form, px, weight, centred) => {
      const lines = form === "2" ? L.two : form === "s" ? [L.stem, L.tail]
        : [form === "t" ? L.tail : L.name];
      const cap = capHeight(px, weight);
      const x = L.spot[0] * k, y = L.spot[1] * k;
      // The first baseline, in em below the label's spot. A hall's name goes
      // one line above the last word, which stays where it is without it, in
      // line with those of the sections beside it; with none beside it, the
      // two lines are centred like any others.
      const first = form === "2" || centred ? -0.22 : form === "s" ? -0.8 : 0.35;
      const boxes = lines.map((ln, i) => {
        const w = textWidth(ln, px, weight) / 2, base = y + (first + i * 1.15) * px;
        return [x - w, base - cap, x + w, base];
      });
      return { form, lines, first, px, gap: 0.61 * cap, boxes };
    };
    const clear = (boxes, gap, skip) => !taken.some(t => !(skip && t.L && skip(t.L, t))
      && boxes.some(q => q[0] - gap < t.box[2] && q[2] + gap > t.box[0]
                      && q[1] - gap < t.box[3] && q[3] + gap > t.box[1]));
    const put = (L, c) => {
      L.next = c;
      if (c) for (const box of c.boxes) taken.push({ box, L });
    };
    // The form that fits inside the room, if one does.
    const inside = (L, px, weight) => {
      const availW = 2 * (L.a.hw || 0) * k * 0.9, availH = 2 * (L.a.r || 0) * k;
      if (textWidth(L.name, px, weight) <= availW && px * 1.1 <= availH) return "1";
      if (L.two && Math.max(textWidth(L.two[0], px, weight), textWidth(L.two[1], px, weight)) <= availW
          && px * 2.3 <= availH * 1.25) return "2";
      if (L.tail && textWidth(L.tail, px, weight) <= availW && px * 1.1 <= availH) return "t";
      return "";
    };
    // Sections of one hall, side by side in a row.
    const inRow = (L, o) => o.stem === L.stem && Math.abs(o.spot[1] - L.spot[1]) * k < 1;
    // A last word need not keep off its hall's name over its own row, nor the
    // name off the last words of that row: they are one line and the next.
    const underName = (L) => (o, t) => t.hall && inRow(L, o);
    // Put the hall's name over the first of `members` (sections of one hall
    // showing their last word) where it is clear.
    const nameHall = (members, px, weight) => {
      for (const L of members) {
        if (!L.next || L.next.form !== "t") continue;
        const row = (o) => inRow(L, o);
        if (!labels.some(o => o !== L && row(o))) {
          const c = lay(L, "s", px, weight, true);
          if (!clear(c.boxes, c.gap, (o) => o === L)) continue;
          for (let i = taken.length - 1; i >= 0; i--) if (taken[i].L === L) taken.splice(i, 1);
          put(L, c);
          return;
        }
        const c = lay(L, "s", px, weight);
        if (!clear([c.boxes[0]], c.gap, row)) continue;
        L.next = c;
        taken.push({ box: c.boxes[0], L, hall: true });
        return;
      }
    };
    const halls = (list) => {
      const by = {};
      for (const L of list) if (L.tail) (by[L.stem] || (by[L.stem] = [])).push(L);
      return Object.keys(by).map(key => by[key]);
    };
    const named = (g) => g.some(L => L.next && L.next.form !== "t");
    for (const L of labels) L.next = null;

    // The selected rooms.
    const hotPx = 13 * fs, px = 12 * fs, sparePx = 11 * fs;
    const hots = labels.filter(L => hot.has(L.ai));
    const rest = labels.filter(L => !hot.has(L.ai) && !L.unused);
    const spare = labels.filter(L => !hot.has(L.ai) && L.unused);
    for (const L of hots) {
      const wide = textWidth(L.name, hotPx, "700") > 2 * (L.a.hw || 0) * k * 0.9;
      put(L, lay(L, inside(L, hotPx, "700") || (L.tail ? "t" : (L.two && wide) ? "2" : "1"), hotPx, "700"));
    }
    for (const g of halls(hots)) {
      if (named(g)) continue;
      // Several sections selected together: the name goes over the middle one.
      const cx = g.reduce((n, L) => n + L.spot[0], 0) / g.length;
      const cy = g.reduce((n, L) => n + L.spot[1], 0) / g.length;
      const far = (L) => Math.hypot(L.spot[0] - cx, L.spot[1] - cy);
      nameHall(g.slice().sort((p, q) => far(p) - far(q)), hotPx, "700");
    }

    // The labels that fit inside their rooms.
    const past = [];
    for (const L of rest) {
      const form = inside(L, px, "600");
      if (!form) { past.push(L); continue; }
      const c = lay(L, form, px, "600");
      if (clear(c.boxes, c.gap, form === "t" ? underName(L) : null)) put(L, c);
    }
    // A label that runs past its room keeps off the symbols as well, and is
    // set on two lines where it can be, which keeps it nearer its room.
    for (const ic of icons) {
      const x = ic.spot[0] * k, y = ic.spot[1] * k, r = 8 * ic.size;
      taken.push({ box: [x - r, y - r, x + r, y + r] });
      if (ic.note) {        // the name under a bare marker
        const w = textWidth(ic.note, 11 * fs, "600") / 2;
        taken.push({ box: [x - w, y + 21 - 8 * fs, x + w, y + 21] });
      }
    }
    past.sort((p, q) => (q.a.r || 0) - (p.a.r || 0));
    for (const L of past) {
      for (const form of (L.tail ? ["t"] : L.two ? ["2", "1"] : ["1"])) {
        const c = lay(L, form, px, "600");
        if (!clear(c.boxes, c.gap, form === "t" ? underName(L) : null)) continue;
        put(L, c);
        break;
      }
    }
    // A hall none of whose sections says its name: over the largest it can.
    for (const g of halls(labels.filter(L => !L.unused || hot.has(L.ai)))) {
      if (named(g)) continue;
      nameHall(g.filter(L => !hot.has(L.ai)).sort((p, q) => (q.a.r || 0) - (p.a.r || 0)), px, "600");
    }
    // The floors the arrows lead to. Other names keep off the heads as well.
    const wayPx = 12 * fs, wayCap = capHeight(wayPx, "600");
    const edge = [(mid[0] - bw / 2) * k, (mid[1] - bh / 2) * k, (mid[0] + bw / 2) * k, (mid[1] + bh / 2) * k];
    for (const A of ways) {
      const r = A.half * k;
      taken.push({ box: [A.side[0] * k - r, A.side[1] * k - r, A.side[0] * k + r, A.side[1] * k + r] });
    }
    for (const A of ways) {
      A.next = null;
      const long = A.len * k;
      if (long < (A.brief ? MAP_ARROW.short : MAP_ARROW.named)) continue;
      // Far enough from the head to be clear of it, as of everything else.
      const gap = 0.61 * wayCap, off = gap + 1;
      const spots = [[A.ux, A.uy, A.tip, off], [-A.uy, A.ux, A.side, A.half * k + off], [A.uy, -A.ux, A.side, A.half * k + off]];
      const onRoom = b => roomRings.some(ring =>
        [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]]
          .some(([x, y]) => inRing(x / k, y / k, ring))
        || ring.some(([x, y]) => x * k > b[0] && x * k < b[2] && y * k > b[1] && y * k < b[3]));
      search: for (const lines of A.forms) {
        const hw = Math.max(...lines.map(ln => textWidth(ln, wayPx, "600"))) / 2;
        const hh = (wayCap + (lines.length - 1) * 1.15 * wayPx) / 2;
        // A small arrow's name does not go over a room at all: there it
        // would be read as the room's.
        for (const offRooms of (long < MAP_ARROW.named ? [true] : [true, false])) for (const [ex, ey, from, off] of spots) {
          const reach = off + Math.abs(ex) * hw + Math.abs(ey) * hh;
          const x = from[0] * k + ex * reach, y = from[1] * k + ey * reach;
          const b = [x - hw, y - hh, x + hw, y + hh];
          if (b[0] < edge[0] || b[1] < edge[1] || b[2] > edge[2] || b[3] > edge[3]) continue;
          if (!clear([b], gap)) continue;
          if (offRooms && onRoom(b)) continue;
          if (A.others.some(o => b[0] < o[2] * k && b[2] > o[0] * k && b[1] < o[3] * k && b[3] > o[1] * k)) continue;
          A.next = { lines, x: x * u, y: (y - hh + wayCap) * u };
          taken.push({ box: b });
          break search;
        }
      }
    }
    // The rooms the conference does not use, if nothing above was left out.
    if (rest.every(L => L.next)) {
      spare.sort((p, q) => (q.a.r || 0) - (p.a.r || 0));
      for (const L of spare) {
        const fit = inside(L, sparePx, "500");
        for (const form of (fit ? [fit] : L.tail ? ["t"] : L.two ? ["2", "1"] : ["1"])) {
          const c = lay(L, form, sparePx, "500");
          if (!clear(c.boxes, c.gap, form === "t" ? underName(L) : null)) continue;
          put(L, c);
          break;
        }
      }
    }

    for (const L of labels) {
      const c = L.next, form = c ? c.form + c.first : "";
      if (form !== L.shown) {
        L.shown = form;
        L.t.textContent = "";
        if (c) c.lines.forEach((ln, i) => {
          const ts = mk("tspan", { x: String(L.spot[0]), dy: (i ? 1.15 : c.first) + "em" });
          ts.textContent = ln;
          L.t.appendChild(ts);
        });
      }
      L.t.style.display = c ? "" : "none";
      if (!c) continue;
      L.t.setAttribute("y", L.spot[1]);
      L.t.setAttribute("font-size", c.px * u);
      L.t.setAttribute("stroke-width", 3.5 * u);
    }
    for (const A of ways) {
      const c = A.next;
      A.t.style.display = c ? "" : "none";
      if (!c) continue;
      const form = c.lines.join(" / ");
      if (form !== A.shown) {
        A.shown = form;
        A.t.textContent = "";
        c.lines.forEach((ln, i) => {
          A.t.appendChild(mk("tspan", { dy: i ? "1.15em" : "0" })).textContent = ln;
        });
      }
      for (const ts of A.t.childNodes) ts.setAttribute("x", c.x);
      A.t.setAttribute("x", c.x);
      A.t.setAttribute("y", c.y);
      A.t.setAttribute("font-size", wayPx * u);
      A.t.setAttribute("stroke-width", 3 * u);
    }
  }

  const zoomBtn = (label, d, fn) => el("button", {
    class: "map-zoom-btn", type: "button", title: label, "aria-label": label,
    html: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="' + d + '"/></svg>',
    onclick: (e) => { e.stopPropagation(); fn(); },
  });
  const zin  = zoomBtn("Zoom in", "M3 8h10M8 3v10", () => glideBy(1.6));
  const zout = zoomBtn("Zoom out", "M3 8h10", () => glideBy(1 / 1.6));
  const zfit = zoomBtn("Show the whole floor",
    "M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10", () => glideBy(0));
  stage.appendChild(el("div", { class: "map-zoom" }, [zin, zout, zfit]));
  // Go to another floor, which arrives from the side a swipe would bring it.
  function goFloor(to) {
    if (to === mi || to < 0 || to >= MAPS.length) return;
    // A floor lined up with this one opens at the same place and zoom.
    const next = MAPS[to].box || [];
    _mapCam = next.length === 4 && next.every((v, i) => v === box[i])
      ? { mi: to, cx: cam.cx, cy: cam.cy, z: cam.z } : null;
    _mapSlide = to > mi ? "up" : "down";
    setMapView(to, sel, true);
  }
  // The floor marks: shown now, as this floor arrives, and again for as long
  // as a pull towards another floor lasts (`hold`). Then they fade.
  let rail = null, railTimer = 0;
  function showRail(hold) {
    if (!rail) return;
    clearTimeout(railTimer);
    rail.classList.add("on");
    if (!hold) railTimer = setTimeout(() => rail.classList.remove("on"), 1200);
  }
  if (MAPS.length > 1) {
    rail = el("div", { class: "map-rail", "aria-hidden": "true" });
    MAPS.forEach((x, i) => rail.appendChild(el("i", i === mi ? { class: "on" } : {})));
    stage.appendChild(rail);
    showRail(false);
  }
  view.appendChild(stage);

  // ---- an elevator's floors ----
  // A tap on an elevator lists the floors of the map it stops at, and a tap
  // on one of those goes there. The list stands under the elevator, or over
  // it where there is no room under, and goes when the map moves.
  let menu = null, menuOf = -1;
  function closeMenu() {
    if (!menu) return false;
    menu.remove();
    menu = null; menuOf = -1;
    return true;
  }
  function openMenu(ai) {
    closeMenu();
    const a = areas[ai], spot = a.c || a.at;
    const stops = (a.to || []).concat(mi).sort((p, q) => q - p);
    menu = el("div", { class: "map-menu", role: "menu" });
    menuOf = ai;
    for (const to of stops) {
      const there = MAPS[to];
      const item = el("button", {
        class: "map-menu-item", type: "button", role: "menuitem",
        onclick: (e) => { e.stopPropagation(); closeMenu(); goFloor(to); },
      }, there.building === m.building && there.floor ? there.floor : mapFloorLabel(there));
      if (to === mi) { item.disabled = true; item.setAttribute("aria-current", "true"); }
      menu.appendChild(item);
    }
    stage.appendChild(menu);
    const x = W / 2 + (spot[0] - cam.cx) * K, y = H / 2 + (spot[1] - cam.cy) * K;
    const w = menu.offsetWidth, h = menu.offsetHeight, gap = 14;
    const left = Math.max(6, Math.min(W - w - 6, x - w / 2));
    const top = y + gap + h <= H - 6 || y - gap - h < 6 ? y + gap : y - gap - h;
    menu.style.left = left + "px";
    menu.style.top = Math.max(6, Math.min(H - h - 6, top)) + "px";
  }

  // ---- camera ----
  const cam = (_mapCam && _mapCam.mi === mi)
    ? { cx: _mapCam.cx, cy: _mapCam.cy, z: _mapCam.z }
    : { cx: mid[0], cy: mid[1], z: 1 };
  let W = 1, H = 1, K = 1;    // stage size in px; px per map unit
  const fitK = () => Math.min(W / bw, H / bh);
  const clampZ = (z) => Math.max(1, Math.min(MAP_MAX_ZOOM, z));
  function applyCam() {
    closeMenu();
    W = stage.clientWidth || 1; H = stage.clientHeight || 1;
    cam.z = clampZ(cam.z);
    K = fitK() * cam.z;
    const vw = W / K, vh = H / K;
    // The view may not slide off the floor: where the floor is narrower than
    // the view, it stays centred.
    const slackX = Math.max(0, (bw - vw) / 2), slackY = Math.max(0, (bh - vh) / 2);
    cam.cx = Math.max(mid[0] - slackX, Math.min(mid[0] + slackX, cam.cx));
    cam.cy = Math.max(mid[1] - slackY, Math.min(mid[1] + slackY, cam.cy));
    svg.setAttribute("viewBox", (cam.cx - vw / 2) + " " + (cam.cy - vh / 2) + " " + vw + " " + vh);
    for (const mark of marks) mark.place(K, 1 / K);
    layLabels(K, 1 / K);
    zin.disabled = cam.z >= MAP_MAX_ZOOM - 1e-6;
    zout.disabled = zfit.disabled = cam.z <= 1 + 1e-6;
    _mapCam = { mi, cx: cam.cx, cy: cam.cy, z: cam.z };
  }
  // Zoom by `f`, keeping the map point under the screen point (px, py) still.
  function zoomAt(px, py, f) {
    const r = stage.getBoundingClientRect();
    const ox = px - r.left - W / 2, oy = py - r.top - H / 2;
    const ux = cam.cx + ox / K, uy = cam.cy + oy / K;
    cam.z = clampZ(cam.z * f);
    const k2 = fitK() * cam.z;
    cam.cx = ux - ox / k2; cam.cy = uy - oy / k2;
    applyCam();
  }
  // The same, eased over a few frames, for the buttons and the double tap.
  // f = 0 means "back to the whole floor".
  let anim = 0;
  const still = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function glideAt(px, py, f) {
    cancelAnimationFrame(anim);
    const z0 = cam.z, z1 = f ? clampZ(cam.z * f) : 1;
    if (Math.abs(z1 - z0) < 1e-6) return;
    if (still) { zoomAt(px, py, z1 / z0); return; }
    const t0 = performance.now();
    const step = (now) => {
      if (!stage.isConnected) return;
      const t = Math.min(1, (now - t0) / 180);
      const z = z0 * Math.pow(z1 / z0, 1 - Math.pow(1 - t, 3));
      zoomAt(px, py, z / cam.z);
      if (t < 1) anim = requestAnimationFrame(step);
    };
    anim = requestAnimationFrame(step);
  }
  function glideBy(f) {
    const r = stage.getBoundingClientRect();
    glideAt(r.left + W / 2, r.top + H / 2, f);
  }

  // ---- gestures ----
  const pts = new Map();      // the pointers that are down: id -> { x, y }
  let drag = null;            // { x, y, t, moved, page, vertical, dy, shut } of the pointer that began the gesture
  let pinch = null;           // the last two-finger sample: { d, mx, my }
  const twoFingers = () => {
    const [a, b] = [...pts.values()];
    return { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 };
  };
  stage.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".map-zoom, .map-menu")) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    cancelAnimationFrame(anim);
    // A press anywhere else on the map puts an elevator's list away.
    const shut = menuOf;
    closeMenu();
    try { stage.setPointerCapture(e.pointerId); } catch (_) {}
    pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pts.size === 1) {
      // Whether the drag pans the map or pages between floors is decided
      // once it has a direction (see pointermove).
      drag = { x: e.clientX, y: e.clientY, t: e.timeStamp, moved: false,
               page: false, vertical: null, dy: 0, shut };
    } else {
      if (drag && drag.page) showRail(false);
      if (drag) { drag.moved = true; drag.page = false; drag.vertical = false; }
      settle(false);
      pinch = pts.size === 2 ? twoFingers() : null;
    }
  });
  // Put the map back where it belongs after a pull that did not turn the page.
  function settle(eased) {
    svg.style.transition = eased && !still ? "transform .18s ease-out, opacity .18s ease-out" : "none";
    svg.style.transform = "";
    svg.style.opacity = "";
  }
  const pageTarget = (dy) => {
    const to = mi + (dy < 0 ? 1 : -1);
    return to >= 0 && to < MAPS.length ? to : -1;
  };
  stage.addEventListener("pointermove", (e) => {
    const p = pts.get(e.pointerId);
    if (!p) return;
    if (pts.size === 1 && drag) {
      // A press that barely moves is a tap, not a pan.
      if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 6) return;
      drag.moved = true;
      stage.classList.add("dragging");
      const dy = e.clientY - drag.y;
      if (drag.vertical === null) {
        drag.vertical = Math.abs(dy) > Math.abs(e.clientX - drag.x);
        // An up or down drag pages between floors when the map cannot pan
        // that way: the floor is no taller than the view, or the view is
        // already at that edge of it. Otherwise it pans, like any other drag.
        const slackY = Math.max(0, (bh - H / K) / 2);
        const room = dy > 0 ? cam.cy - (mid[1] - slackY) : mid[1] + slackY - cam.cy;
        drag.page = MAPS.length > 1 && drag.vertical && room * K < 1;
        if (drag.page) showRail(true);
      }
      if (drag.page) {
        // The map follows the finger part of the way, and barely at all when
        // there is no floor in that direction.
        drag.dy = dy;
        const open = pageTarget(dy) >= 0;
        svg.style.transition = "none";
        svg.style.transform = "translateY(" + (dy * (open ? 0.6 : 0.12)) + "px)";
        svg.style.opacity = open ? String(Math.max(0.35, 1 - Math.abs(dy) / (H * 0.9))) : "";
        p.x = e.clientX; p.y = e.clientY;
        return;
      }
      cam.cx -= (e.clientX - p.x) / K; cam.cy -= (e.clientY - p.y) / K;
      p.x = e.clientX; p.y = e.clientY;
      applyCam();
    } else {
      p.x = e.clientX; p.y = e.clientY;
      if (pts.size === 2 && pinch) {
        const s = twoFingers();
        cam.cx -= (s.mx - pinch.mx) / K; cam.cy -= (s.my - pinch.my) / K;
        zoomAt(s.mx, s.my, s.d / pinch.d);
        pinch = s;
      }
    }
  });
  const lift = (e) => {
    if (!pts.has(e.pointerId)) return;
    pts.delete(e.pointerId);
    try { stage.releasePointerCapture(e.pointerId); } catch (_) {}
    pinch = null;
    if (pts.size) return;     // a finger is still down: it carries on panning
    stage.classList.remove("dragging");
    const d = drag;
    drag = null;
    if (d && d.page) {
      // Far enough, or a quick flick: turn the page. Otherwise spring back.
      const far = Math.abs(d.dy) >= Math.min(72, H * 0.2);
      const flick = e.timeStamp - d.t < 300 && Math.abs(d.dy) >= 28;
      const to = pageTarget(d.dy);
      if (e.type === "pointerup" && (far || flick) && to >= 0) {
        goFloor(to);
        return;
      }
      settle(true);
      showRail(false);
      return;
    }
    if (!d || d.moved || e.type !== "pointerup") return;
    // A tap. Two in quick succession at one place zoom in; otherwise a tap on
    // a room selects it.
    if (_mapLastTap && e.timeStamp - _mapLastTap.t < 320
        && Math.hypot(e.clientX - _mapLastTap.x, e.clientY - _mapLastTap.y) < 30) {
      _mapLastTap = null;
      glideAt(e.clientX, e.clientY, 2);
      return;
    }
    _mapLastTap = { t: e.timeStamp, x: e.clientX, y: e.clientY };
    const under = document.elementFromPoint(e.clientX, e.clientY);
    // On an arrow along the stairs, or the name of the floor it leads to.
    // On an elevator: its floors. A tap that put a list away does no more
    // than that, unless it is on another elevator.
    const car = under && under.closest && under.closest("[data-lift]");
    if (car && stage.contains(car)) {
      if (+car.getAttribute("data-lift") !== d.shut) openMenu(+car.getAttribute("data-lift"));
      return;
    }
    if (d.shut >= 0) return;
    const way = under && under.closest && under.closest("[data-to]");
    if (way && stage.contains(way)) { goFloor(+way.getAttribute("data-to")); return; }
    const room = under && under.closest && under.closest("[data-area]");
    if (room && stage.contains(room)) pick(+room.getAttribute("data-area"));
  };
  stage.addEventListener("pointerup", lift);
  stage.addEventListener("pointercancel", lift);
  stage.addEventListener("wheel", (e) => {
    // Over the map the wheel only ever zooms. At either end of the zoom range
    // it does nothing, rather than start scrolling the page instead.
    e.preventDefault();
    cancelAnimationFrame(anim);
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? H : 1;
    zoomAt(e.clientX, e.clientY, Math.exp(-e.deltaY * unit * (e.ctrlKey ? 0.01 : 0.0016)));
  }, { passive: false });

  // ---- the selection ----
  function paint() {
    const picked = mapSelection(sel);
    hot = new Set(picked && picked.mi === mi ? picked.areas : []);
    for (const ai in shapes) {
      const on = hot.has(+ai);
      shapes[ai].classList.toggle("hot", on);
      // Selected rooms are drawn after the other rooms, so a neighbour
      // cannot cut their outline.
      if (on) svg.insertBefore(shapes[ai], overRooms);
    }
    for (const mark of marks) mark.node.classList.toggle("hot", hot.has(mark.ai));
    applyCam();
  }
  function pick(ai) {
    sel = "#" + mi + ":" + ai;
    setMapView(mi, sel, false);
    paint();
  }

  paint();
  fitName();
  let ro = null;
  if (typeof ResizeObserver === "function") {
    ro = new ResizeObserver(() => { if (stage.isConnected) { fitName(); applyCam(); } });
    ro.observe(stage);
  }
  _mapCtl = {
    stage, glideBy, closeMenu,
    // Page to the next (+1) or previous (-1) floor; false when there is only
    // the one floor and so nothing to page through.
    page(by) { if (MAPS.length < 2) return false; goFloor(mi + by); return true; },
    dispose() { cancelAnimationFrame(anim); clearTimeout(railTimer); if (ro) ro.disconnect(); },
  };
}

/* +, − and 0 zoom the map on screen in, out and back to the whole floor;
   Page Down and Page Up go to the next and the previous floor. Escape puts
   away the list of an elevator's floors, when one is open. */
document.addEventListener("keydown", (e) => {
  if (!_mapCtl || !_mapCtl.stage.isConnected) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const t = e.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT"
            || t.isContentEditable)) return;
  if (document.querySelector(".sheet-overlay")) return;
  if (e.key === "Escape") {
    if (_mapCtl.closeMenu()) { e.preventDefault(); e.stopImmediatePropagation(); }
    return;
  }
  if (e.key === "+" || e.key === "=") _mapCtl.glideBy(1.6);
  else if (e.key === "-" || e.key === "_") _mapCtl.glideBy(1 / 1.6);
  else if (e.key === "0") _mapCtl.glideBy(0);
  else if (e.key === "PageDown" || e.key === "PageUp") {
    if (!_mapCtl.page(e.key === "PageDown" ? 1 : -1)) return;
  }
  else return;
  e.preventDefault();
});

function pageTitleFor(tab, top) {
  if (top.view.startsWith("map:")) return "Map";
  if (top.view === "hidden") return "Hidden";
  if (top.view.startsWith("talk:")) {
    const t = talkMap[top.view.slice(5)];
    return (t && (t.code || t.id)) || "Talk";
  }
  if (top.view.startsWith("session:")) {
    const s = sessionMap[top.view.slice(8)];
    return (s && (s.code || s.id)) || "Session";
  }
  if (top.view.startsWith("searchresults:")) {
    // "searchresults:<mode>:<query>"
    const rest = top.view.slice("searchresults:".length);
    const ci = rest.indexOf(":");
    const query = ci < 0 ? rest : rest.slice(ci + 1);
    return query || "Search";
  }
  return ({ sessions: "Sessions", talks: "Talks", search: "Find", me: "My Schedule" })[tab];
}

function render() {
  // Schedule may have changed since the last render — drop the memoised
  // "partial sessions" Set so it gets recomputed lazily on first lookup.
  invalidatePartial();

  // On wide screens Me is shown permanently in the right pane, so the
  // LEFT pane must never sit on the Me tab. If state restored to Me (or
  // a deep link selected it) while wide, fall back to Sessions for the
  // left column. (switchTab guards the interactive path; this guards
  // restored/initial state.)
  if (isWide() && state.activeTab === "me") {
    state.activeTab = "sessions";
  }

  const tab = state.activeTab;
  const stack = state.tabStacks[tab];
  const top = stack[stack.length - 1];

  // Take the outgoing view out of the page before anything below changes
  // the body's attributes or measures the bars. Those attributes restyle
  // everything under the body, and a measurement makes the browser finish
  // that at once: with a long list still in place it restyled and laid out
  // thousands of rows that were about to be thrown away, which was most of
  // the wait when leaving such a list.
  const c = $("#content");
  disconnectBylineObservers(c);
  disposeMap();
  c.innerHTML = "";
  winDrop("content");
  c.classList.remove("win-list");

  // Set the top-bar title text. (The Me tab's "My Schedule" → "Me" collapse
  // happens AFTER the active-tab/back-button attributes below are applied,
  // since the title's available width depends on them — see fitTitle call.)
  $("#page-title").textContent = pageTitleFor(tab, top);
  // Back is meaningful whenever there's something to pop on this tab's
  // stack — which now includes temporary click-search results pushed on
  // top of a detail view.
  $("#back-btn").hidden = stack.length <= 1;

  // Only toggle active state on the LEFT tab bar's buttons. The right
  // pane's Me button (#me-tabbar .tab-btn) is permanently active and must
  // not be cleared when the left pane is on Sessions/Talks/Search.
  $$("#tabbar .tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  document.body.dataset.activeTab = tab;
  // Coarse view kind, independent of which tab we're on. Used by CSS to
  // decide where talk bubbles should nest-indent under their sessions:
  // the Me schedule, any session detail, and any search-results view all
  // show that parent/child relationship; the flat top-level Sessions and
  // Talks lists do not.
  const viewKind =
      top.view.startsWith("session:")       ? "session-detail"
    : top.view.startsWith("talk:")          ? "talk-detail"
    : top.view.startsWith("searchresults:") ? "search-results"
    : top.view.startsWith("map:")           ? "map"
    : top.view === "hidden"                 ? "search-results"
    : (tab === "search")                    ? "search-results"
    : (tab === "me")                        ? "schedule"
    :                                         "list";
  document.body.dataset.activeView = viewKind;

  // Now that data-active-tab / data-active-view are set (they drive the
  // title's grid placement and thus its available width), collapse the Me
  // tab's "My Schedule" to "Me" if it can't fit on one line at this zoom.
  if (tab === "me" && top.view === "list") {
    fitTitle($("#page-title"), "My Schedule", "Me");
  }

  // Show-past control + Days/Types: visible on top-level list views and
  // on the temporary click-search results view (which is itself a list).
  //
  // In two-pane (wide) mode the Me pane is permanently shown on the right,
  // and Me is a Show-past-affected list. So the bar must stay up regardless
  // of what the LEFT pane is showing — clicking a Me bubble pushes a
  // Session/Talk detail onto the left stack, but Me is still open on the
  // right and the toggle still governs it. (On narrow screens there's no
  // such pane, so the original list-only rule still applies.)
  const showPastVisible = isWide()
                          || top.view === "list"
                          || top.view.startsWith("searchresults:");
  $("#bottom-controls").hidden = !showPastVisible;
  updateConcludedButton();
  updateDateRangeLabel();
  fitBottomControls();
  if (!showPastVisible && state.typesPanelOpen) {
    state.typesPanelOpen = false;
  }

  _addAllHits = null;
  renderTopbarExtras(tab, top);

  if (top.view === "list") {
    if      (tab === "sessions") renderSessionsList(c);
    else if (tab === "talks")    renderTalksList(c);
    else if (tab === "search")   renderSearch(c);
    else if (tab === "me")       renderMe(c);
  } else if (top.view.startsWith("session:")) {
    renderSessionDetail(c, top.view.slice(8));
  } else if (top.view.startsWith("talk:")) {
    renderTalkDetail(c, top.view.slice(5));
  } else if (top.view.startsWith("searchresults:")) {
    renderClickSearchResults(c, top.view.slice("searchresults:".length));
  } else if (top.view.startsWith("map:")) {
    renderMapView(c, top.view.slice(4));
  } else if (top.view === "hidden") {
    renderHiddenList(c);
  }

  // Types-panel + indicator are layout-dependent, so refresh after DOM swap.
  refreshTypesPanel();
  noteScrollbarRoom();
  updateStickyAll();
  // On a Talk/Session detail (wide only), make sure the keyboard cursor lands on
  // a real item: keep it when it's already one of this view's items — the bubble
  // the user clicked to get here IS the main item, and a child they arrowed to
  // stays put — otherwise default to the detail's own header so the "main
  // bubble" reads as selected on entry (incl. deep links / Back into a detail).
  if (isWide() && (top.view.startsWith("talk:") || top.view.startsWith("session:"))) {
    const mainId = top.view.startsWith("talk:") ? top.view.slice(5) : top.view.slice(8);
    // Only a real bubble/header cursor carries into the freshly built detail (the
    // bubble that opened it, or a child you arrowed to). Author/pill keys are
    // generic ("author:0") and would wrongly survive across talks, so they fall
    // back to the header here.
    const ids = new Set(navItems().filter(isSchedulable).map(itemId));
    // (Not while items are selected by a hold: letting the last-touched one
    // go leaves no cursor, and the rest stay selected.)
    if (!_pick && (!_selCursorId || !ids.has(_selCursorId))) {
      _selIds = new Set([mainId]);
      _selCursorId = mainId; _selAnchorId = mainId; _selPillIdx = -1;
    }
  }
  // Re-paint the keyboard-nav selection ring (item or suggestion pill) on the
  // freshly built DOM.
  applySelection();

  // The permanently-affixed right-hand Me pane (wide screens only). It's
  // rebuilt on every render so that adding/removing items from the left
  // pane is reflected immediately on the right. No-op on narrow screens.
  renderMePane();

  // Restore scroll position after the DOM has actually flushed. Prefer the
  // robust bubble anchor (survives filters/hiding/resize); fall back to the
  // absolute scrollY when there's no anchor (bubble-less view) or its target
  // is gone from the freshly-rendered list.
  const target = top.scrollY || 0;
  const anchor = top.scrollAnchor || null;
  const place = () => {
    if (!(anchor && restoreListAnchor(anchor))) setLeftScrollTop(target);
    winSync();   // a windowed list: the rows for where it now stands
  };
  // Restore the scroll position SYNCHRONOUSLY now, before the per-bubble byline
  // fits run. Those fits are queued in makeBubble's requestAnimationFrame (set up
  // while building the DOM just above) and fire next frame; each fits its byline
  // only if it's then on-screen. But innerHTML reset scrollTop to 0, so without
  // restoring first the fit pass would shorten the TOP of the list while the user
  // is actually scrolled elsewhere — leaving the genuinely visible bylines to the
  // async observer, which re-fits them a paint later (the unshorten/reshorten
  // flash on returning to a scrolled list). Positioning first makes the visible
  // region correct at fit time. The rAF passes below re-apply it once layout has
  // fully settled (connectors, expansions) in case the anchor shifted.
  place();
  // The Me schedule's connectors are drawn now as well, so that the first
  // frame shown has them: the list has just been built anew, and would stand
  // without any until the draw two frames on, which made every connector
  // blink when one session was opened. That later draw stays, for what has
  // not settled yet. No other list has these.
  if (state.activeTab === "me" && currentTopView() === "list") drawMeConnectors();
  requestAnimationFrame(() => {
    place();
    requestAnimationFrame(() => {
      place();
      // Draw the Me-tab session→talk connector tree once the layout
      // has settled. This is a no-op on every other tab/view.
      drawMeConnectors();
      // Same elbow treatment for a Session detail view (no-op elsewhere).
      drawSessionDetailConnectors();
      // Inline-expansion elbows on the Sessions list (no-op elsewhere).
      drawSessionListConnectors();
      // After the connectors, which can move rows.
      updateStickyAll();
    });
  });
}

/* =============================================================== */
/* navigation                                                       */
/* =============================================================== */

function snapshotScroll() {
  const stack = state.tabStacks[state.activeTab];
  if (!stack.length) return;
  const entry = stack[stack.length - 1];
  // Keep the absolute scrollY as a fallback (used for views with no bubbles,
  // e.g. a talk-detail page, and for older sync codes that carry only it).
  entry.scrollY = leftScrollTop();
  // The PRIMARY position record: the nearest session/talk bubble + its offset.
  // This is what we restore from when possible, because it survives the list
  // changing height (past talks hidden, filters toggled, text resized) — an
  // absolute scrollY would point at the wrong content after any of those.
  // Null on views with no bubbles; restore then falls back to scrollY.
  entry.scrollAnchor = captureListAnchor();
}

/* #content is the scroll container in BOTH layouts now — the narrow app-shell
   flex column makes #content the only scroller, and the wide layout already
   scrolled #content (its scrollbar sits at the left pane's right edge). So
   both helpers simply read/write #content.scrollTop; the old window-scroll
   branch for narrow is gone along with window scrolling. */
function leftScrollTop() {
  const c = $("#content");
  return c ? c.scrollTop : 0;
}
function setLeftScrollTop(y) {
  const c = $("#content");
  if (c) c.scrollTop = y;
}

/* Re-render the current view in place while keeping the user looking at the
   same session/talk. Use this for changes that alter the list's CONTENT or
   HEIGHT without changing which view we're on — toggling Show past, turning
   type filters on/off, changing the day filter. Snapshotting the live scroll
   into the current stack entry first means render()'s own restore path picks
   up the fresh bubble anchor and re-pins it after the list rebuilds, instead
   of a stale absolute scrollY yanking the user somewhere unrelated (or to the
   top) once items above the fold appear/disappear. */
function rerenderPreservingAnchor() {
  snapshotScroll();
  render();
}

function navigate(view) {
  snapshotScroll();
  // Persist the CURRENT view's scroll into the CURRENT history entry before we
  // push the next one — otherwise pressing Back later restores this entry's
  // stale (push-time) snapshot and loses the user's scroll place.
  _replaceNav();
  state.tabStacks[state.activeTab].push({ view, scrollY: 0 });
  _pushNav();   // record a new browser-history entry for this drill-down
  saveState();
  render();
}

function back() {
  const stack = state.tabStacks[state.activeTab];
  if (stack.length > 1) {
    stack.pop();
    saveState();
    render();
  }
}

/* Go Back the way the top-bar Back button used to, routing through history so it
   stays in sync with the device Back/Forward. Used by the (now header-embedded)
   Back arrow, Esc, and Space/Enter on a detail header. `keepFlag` true preserves
   the engaged keyboard selection (a keyboard Back — Esc / Space-Enter — so the
   ring follows to the origin); false disengages (the mouse Back affordance). */
function triggerBack(keepFlag) {
  selectOriginOnBack();
  if (!keepFlag) _selActive = false;
  if (_navIdx > 0) history.back();
  else if (canGoBack()) back();
}

/* ---- Device / browser Back & Forward button integration ----------------
   The app navigates via per-tab view stacks AND a tab bar, not URLs. To make
   the hardware/browser Back & Forward buttons traverse the FULL navigation
   history — drill-downs and tab switches alike, in the order they happened — we
   give every navigation step ONE browser-history entry whose state holds a
   COMPLETE snapshot of the view: the active tab plus every tab's view stack. So
   Back/Forward (any distance, across tabs) just restore that snapshot — no
   per-tab bookkeeping, no direction math, no forward stack.

   The pushes happen in navigate()/switchTab() inside the user's click/tap, so
   the entry carries the user activation Chrome requires (gesture-less pushState
   entries get flagged skippable by Chrome's "history manipulation" intervention,
   which is what made the old re-arm approach flaky on Chrome). We NEVER push
   from popstate. _navIdx tracks our position so the in-app Back button can
   consume an entry via history.back() without ever stepping off the app. */
let _navIdx = 0;   // our position in browser history (0 = the app's base entry)
let _exiting = false;   // true while a confirmed "Leave" replays past the guard
const _cloneNav = (o) => JSON.parse(JSON.stringify(o));

// A full, restorable view-state. Caller should snapshotScroll() first so the
// active stack's top entry carries the current scroll.
function _navSnapshot() {
  return { tab: state.activeTab, stacks: _cloneNav(state.tabStacks) };
}

function _applyNavSnapshot(snap) {
  if (!snap) return;                 // null => stepping onto the pre-app entry
  state.activeTab = snap.tab;
  state.tabStacks = _cloneNav(snap.stacks);
  saveState();
  render();
}

// Push the current state as a NEW history entry (a forward navigation step).
function _pushNav() {
  _navIdx++;
  try { history.pushState({ fcaIdx: _navIdx, fcaSnap: _navSnapshot() }, ""); }
  catch (_) {}
}

// Overwrite the CURRENT entry's snapshot with live state — for view changes
// that aren't a forward step (Home/reset pops to root), so a later Back/Forward
// never restores a now-stale view from this position.
function _replaceNav() {
  const st = { fcaIdx: _navIdx, fcaSnap: _navSnapshot() };
  // The + menu that was open on this view as it is left (see openAddMenu).
  if (_menuNote) { st.fcaMenu = _menuNote; _menuNote = null; }
  try { history.replaceState(st, ""); }
  catch (_) {}
}

/* ---- Swiping between the talks of a session ----------------------------
   In a talk's detail, a swipe that the page cannot scroll with steps through
   the session's talks, in the session's order, as if they were one page
   after another: a swipe UP (the page already at its end) goes on to the
   next talk, a swipe DOWN (the page already at its top) back to the previous
   one. A talk short enough not to scroll takes both.
   The swipe has to start with the page at that edge, so the flick that
   scrolls to the end of a long abstract does not also change the talk.

   The new talk takes the old one's place in the view stack, so Back still
   leads to wherever the first talk was opened from. At the first and the last
   talk of a session the swipe does nothing. */
const TALK_SWIPE_MIN = 70;     // px the finger must travel, mostly vertically
const TALK_SWIPE_MS = 900;     // and at most this long
/* The talk a swipe brings in starts at its top and stays there. The swipe
   that brought it is still coasting when the finger lifts, and would carry
   straight on into the new page (to its very end, after a quick swipe up). So
   the page is made unscrollable for a moment, which stops the coasting, and
   is put back to its top whenever it moves, until the next touch or a second
   or so has passed. */
let _talkPin = null;
function pinTalkTop() {
  const c = $("#content");
  if (_talkPin) _talkPin();
  let live = true;
  const hold = () => { if (c.scrollTop !== 0) c.scrollTop = 0; };
  const tick = () => { if (live) { hold(); requestAnimationFrame(tick); } };
  c.style.overflowY = "hidden";
  c.scrollTop = 0;
  c.addEventListener("scroll", hold, { passive: true });
  requestAnimationFrame(tick);
  const t1 = setTimeout(() => { c.style.overflowY = ""; hold(); }, 150);
  const t2 = setTimeout(() => _talkPin && _talkPin(), 1200);
  _talkPin = () => {
    live = false;
    clearTimeout(t1); clearTimeout(t2);
    c.removeEventListener("scroll", hold);
    c.style.overflowY = "";
    _talkPin = null;
  };
}
function talkStep(dir) {
  const stack = state.tabStacks[state.activeTab];
  const top = stack && stack[stack.length - 1];
  if (!top || !top.view.startsWith("talk:")) return false;
  const t = talkMap[top.view.slice(5)];
  const list = t ? sessionTalks(sessionMap[t.session_id]) : [];
  const next = list[list.indexOf(t) + dir];
  if (!t || list.indexOf(t) < 0 || !next) return false;
  top.view = "talk:" + next.id;
  top.scrollY = 0;
  top.scrollAnchor = null;
  _replaceNav();
  saveState();
  render();
  const c = $("#content");
  pinTalkTop();
  const cls = dir > 0 ? "talk-in-from-below" : "talk-in-from-above";
  c.classList.remove("talk-in-from-above", "talk-in-from-below");
  void c.offsetWidth;            // restart the animation on a quick second swipe
  c.classList.add(cls);
  setTimeout(() => c.classList.remove(cls), 260);
  return true;
}
(() => {
  const c = $("#content");
  let sw = null;
  const inTalk = () => {
    const stack = state.tabStacks[state.activeTab];
    const top = stack && stack[stack.length - 1];
    return !!(top && top.view.startsWith("talk:"));
  };
  const atTop = () => c.scrollTop <= 0;
  const atEnd = () => c.scrollTop + c.clientHeight >= c.scrollHeight - 1;
  c.addEventListener("touchstart", (e) => {
    sw = null;
    if (_talkPin) _talkPin();      // a new touch has the page again
    if (e.touches.length !== 1 || !inTalk()) return;
    // Not from a field (its own text scrolls and selects) or an open menu.
    if (e.target.closest("textarea, input, select, .add-menu")) return;
    const p = e.touches[0];
    sw = { x: p.clientX, y: p.clientY, t: Date.now(), top: atTop(), end: atEnd() };
  }, { passive: true });
  c.addEventListener("touchmove", (e) => {
    if (e.touches.length !== 1) sw = null;        // a pinch is not a swipe
  }, { passive: true });
  c.addEventListener("touchcancel", () => { sw = null; }, { passive: true });
  c.addEventListener("touchend", (e) => {
    const s = sw; sw = null;
    if (!s || !inTalk() || !e.changedTouches.length) return;
    const p = e.changedTouches[0];
    const dx = p.clientX - s.x, dy = p.clientY - s.y;
    if (Date.now() - s.t > TALK_SWIPE_MS) return;
    if (Math.abs(dy) < TALK_SWIPE_MIN || Math.abs(dy) < 1.5 * Math.abs(dx)) return;
    if (dy < 0 && s.end && atEnd()) talkStep(+1);          // swipe up: next
    else if (dy > 0 && s.top && atTop()) talkStep(-1);     // swipe down: previous
  }, { passive: true });
})();
/* The same from the keyboard: in a talk's detail, Page Down goes on to the
   session's next talk and Page Up back to the previous one, wherever the page
   is scrolled to (the arrow keys and the wheel scroll it). At the first and
   the last talk the key is left to scroll the page as it otherwise would. */
document.addEventListener("keydown", (e) => {
  if (e.key !== "PageDown" && e.key !== "PageUp") return;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
  const t = e.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT"
            || t.isContentEditable)) return;
  if (document.querySelector(".sheet-overlay, .add-menu")) return;
  if (talkStep(e.key === "PageDown" ? +1 : -1)) e.preventDefault();
});

function canGoBack() {
  const stack = state.tabStacks[state.activeTab];
  return !!(stack && stack.length > 1);
}

window.addEventListener("popstate", (e) => {
  const st = e.state;
  // Back (or Forward) with a + menu open closes the menu and nothing else:
  // the step the browser has already taken is taken back, and the popstate
  // of that return, which lands where the app already is, is passed over.
  if (_menuBackUndo) {
    const mine = Date.now() - _menuBackUndo < 1500;
    _menuBackUndo = 0;
    if (mine) return;
  }
  // So does Back with items selected by a hold (see pickStart): it lets
  // them go. With a menu open as well, the menu is what the first Back closes.
  if ((_addMenu || pickAlive()) && !_exiting) {
    if (_addMenu) closeAddMenu(); else clearSelection();
    const wasForward = st && typeof st.fcaIdx === "number" && st.fcaIdx > _navIdx;
    _menuBackUndo = Date.now();
    try { if (wasForward) history.back(); else history.forward(); }
    catch (_) { _menuBackUndo = 0; }
    return;
  }
  // "Next stop is off the app" — either the guard sentinel we planted at
  // startup (the normal case), OR an entry whose state doesn't look like
  // one of ours at all (no fcaIdx and not fcaGuard). The second case is
  // a safety net for browsers that drop our state under some conditions
  // — observed on mobile Chrome when the tab navigates to a blob: URL
  // (the PDF) and then back: depending on bfcache eligibility, the entry
  // we land on may not carry the state seedBackHistory tried to stamp.
  // Without this branch, the next back would step straight off the app
  // (no confirmation). Treating it like the guard re-pins and prompts.
  const isGuard = st && st.fcaGuard;
  const isUnknown = !st || (typeof st.fcaIdx !== "number" && !st.fcaGuard);
  if (isGuard || isUnknown) {
    if (_exiting) { _exiting = false; history.back(); return; }
    snapshotScroll();
    _navIdx = 0;
    try { history.pushState({ fcaIdx: 0, fcaSnap: _navSnapshot() }, ""); } catch (_) {}
    showExitConfirm();
    return;
  }
  _navIdx = st.fcaIdx;
  _applyNavSnapshot(st.fcaSnap);
  // Back to a view that was left through its + menu: the menu is open again.
  // Once only; the note comes off the entry.
  if (st.fcaMenu) { _replaceNav(); reopenAddMenu(st.fcaMenu); }
});

/* Confirmation shown when a device/browser Back would leave the app (we've landed
   on the guard sentinel just below the root). Stay keeps the app put (the base is
   already re-pinned above the guard); Leave replays one more Back past the guard
   to wherever the app was opened from. */
function showExitConfirm() {
  if (document.querySelector(".exit-confirm")) return;   // already asking
  const overlay = el("div", { class: "sheet-overlay exit-confirm" });
  const card    = el("div", { class: "sheet-card" });
  card.appendChild(el("h2", { class: "sheet-title" }, "Leave the app?"));
  card.appendChild(el("p", { class: "sheet-hint" },
    "You’re at the top — pressing Back again would close the app."));
  const btns  = el("div", { class: "sheet-btns" });
  const stay  = el("button", { class: "sheet-btn sheet-btn-cancel" }, "Stay");
  const leave = el("button", { class: "sheet-btn sheet-btn-primary" }, "Leave");
  btns.appendChild(stay);
  btns.appendChild(leave);
  card.appendChild(btns);
  overlay.appendChild(card);
  document.body.appendChild(overlay);

  const doStay  = () => { overlay.remove(); };   // base already re-pinned
  const doLeave = () => {
    overlay.remove();
    _exiting = true;     // BASE → guard (popstate continues) → one more Back exits
    history.back();
  };
  stay.addEventListener("click", doStay);
  leave.addEventListener("click", doLeave);
  overlay.addEventListener("click", e => { if (e.target === overlay) doStay(); });
  card.addEventListener("click", e => e.stopPropagation());
}

// At startup, stamp the restored-from-storage state onto the base history entry
// (so Back works after a reload) and rebuild the active tab's drill chain so
// Back unwinds it one level at a time. Other tabs ride along in each snapshot
// unchanged. The cross-tab history from before a reload can't be reconstructed
// — only the active tab's current depth — which is the natural limit of a fresh
// load. Runs once.
function seedBackHistory() {
  const tab = state.activeTab;
  const depth = (state.tabStacks[tab] || []).length;
  const snapAt = (d) => {
    const stacks = _cloneNav(state.tabStacks);
    stacks[tab] = stacks[tab].slice(0, d);
    return { tab, stacks };
  };
  // Plant a same-document GUARD sentinel BELOW the app base: replace the loaded
  // entry with it, then push the real base on top. A device/browser Back at the
  // root then lands on the guard (popstate fires, the app stays loaded) so we can
  // confirm before leaving — see the popstate handler / showExitConfirm.
  try { history.replaceState({ fcaGuard: true }, ""); } catch (_) {}
  _navIdx = 0;
  try { history.pushState({ fcaIdx: 0, fcaSnap: snapAt(1) }, ""); } catch (_) {}
  for (let d = 2; d <= depth; d++) {
    _navIdx++;
    try { history.pushState({ fcaIdx: _navIdx, fcaSnap: snapAt(d) }, ""); } catch (_) {}
  }
}

/* The element that scrolls the LEFT column right now. On wide screens that's
   #content (its own overflow scroller); on narrow screens the window scrolls
   and there's no element-level scroller, so we return null and callers treat
   that as "the window". Centralised so anchor capture/restore agree on what
   they're measuring against. */
function leftScroller() {
  return isWide() ? $("#content") : null;
}

/* Capture the list item currently anchoring the viewport: the topmost
   .bubble still (partially) in view within `scroller`, recorded as its id +
   parent session id + pixel offset from the scroller's top edge. This is the
   ROBUST scroll position — it survives the list changing height above it
   (talks hidden because they're in the past, type/day filters toggled, text
   resized, etc.), because we re-find the SAME item afterwards rather than
   trusting an absolute pixel scrollY that now points somewhere else.

   `scroller` defaults to the active left scroller; pass an explicit element
   (e.g. the Me pane) to anchor a different container. Null when no bubble is
   in view (an empty list, or a detail view with no bubbles) — callers then
   fall back to absolute scrollY. */
function captureListAnchor(scroller) {
  if (scroller === undefined) scroller = leftScroller();
  // A windowed list may not have drawn the rows for where it stands yet.
  if (!scroller || scroller.id === "content" || scroller.id === "me-content") winSync();
  const topEdge = scroller ? scroller.getBoundingClientRect().top : 0;
  const bubbles = (scroller || document).querySelectorAll(".bubble[data-bubble-id]");
  let best = null;
  for (let i = 0; i < bubbles.length; i++) {
    const b = bubbles[i];
    const r = b.getBoundingClientRect();
    // First bubble whose bottom is still below the top edge — i.e. the
    // topmost one at least partially in view.
    if (r.bottom > topEdge + 1) {
      // Remember a few of the FOLLOWING items' ids too. If the anchor item
      // and its parent session are both gone on restore (e.g. they were in
      // the past and Show past got turned off), restore() walks this chain
      // to the next surviving bubble so we still land near where the user
      // was rather than snapping to the top.
      const fallbacks = [];
      for (let j = i + 1; j < bubbles.length && fallbacks.length < 8; j++) {
        const id = bubbles[j].getAttribute("data-bubble-id");
        if (id) fallbacks.push(id);
      }
      best = {
        id:        b.getAttribute("data-bubble-id"),
        sessionId: b.getAttribute("data-session-id") || "",
        offset:    r.top - topEdge,   // px from scroller top to the bubble top
        fallbacks,                    // ordered ids that followed it in the list
      };
      break;
    }
  }
  return best;
}

/* Re-scroll the freshly-rendered list so `anchor` (from captureListAnchor)
   sits at the same offset from the top it had before. Falls back to the
   anchor's parent SESSION bubble when the original item was a talk inside a
   now-collapsed/hidden session (so the talk bubble no longer exists). When
   neither the item nor its parent session is present any more — e.g. the
   nearest item dropped out because it's in the past and Show past was turned
   off — we step FORWARD through the captured-from list to the next surviving
   bubble so we land as close as possible to where the user was, rather than
   giving up. Returns true if it managed to anchor on something, false if it
   couldn't (caller then falls back to absolute scrollY).

   `scroller` defaults to the active left scroller; pass an explicit element
   to restore within a different container (the Me pane scrolls its own
   #me-content rather than the window/#content). */
function restoreListAnchor(anchor, scroller) {
  if (!anchor) return false;
  if (scroller === undefined) scroller = leftScroller();
  // A windowed list draws only the rows near the screen: have it draw the
  // ones around the item wanted.
  if (!scroller || scroller.id === "content" || scroller.id === "me-content") {
    winReveal([anchor.id, anchor.sessionId].concat(anchor.fallbacks || []),
              scroller ? scroller.id : "content");
  }
  const root = scroller || document;
  const find = (id) =>
    id ? root.querySelector(`.bubble[data-bubble-id="${cssEsc(id)}"]`)
       : null;
  let target = find(anchor.id);
  if (!target && anchor.sessionId) target = find(anchor.sessionId);
  let usedFallback = false;
  if (!target && Array.isArray(anchor.fallbacks)) {
    // The exact item and its session are both gone (hidden/filtered). Walk
    // forward to the next item that's still present and pin THAT to the top
    // edge — the closest surviving position below where the user was.
    for (const fid of anchor.fallbacks) {
      target = find(fid);
      if (target) { usedFallback = true; break; }
    }
  }
  if (!target) return false;
  const topEdge = scroller ? scroller.getBoundingClientRect().top : 0;
  const cur = target.getBoundingClientRect().top - topEdge;
  // For a real anchor hit, restore its exact offset; for a forward-fallback
  // item, sit it at the top edge (offset 0) since we don't know its original
  // position — it wasn't the anchor.
  const wantOffset = usedFallback ? 0 : anchor.offset;
  const delta = cur - wantOffset;
  if (scroller) {
    scroller.scrollTop += delta;
  } else {
    setLeftScrollTop(leftScrollTop() + delta);
  }
  return true;
}

/* CSS.escape shim for attribute-selector safety (ids here are simple, but
   defensive against odd characters). */
function cssEsc(s) {
  if (window.CSS && CSS.escape) return CSS.escape(s);
  return String(s).replace(/["\\\]]/g, "\\$&");
}

/* Collapse All (Sessions root only): close every inline-expanded session at
   once — the inverse of Expand All, sharing the same corner slot. Preserves the
   user's place: the list shrinks above the fold as expansions close, so we
   re-anchor on the item that was at the top of the viewport rather than letting
   the view jump. Expansion state isn't part of the Back/Forward snapshot (it's a
   view preference, like a filter), so this isn't a history step. */
function collapseAllSessions() {
  if (!(state.expandedSessions || []).length) return;

  // Anchor on the current top bubble before the list reflows shorter.
  const anchor = captureListAnchor();

  state.expandedSessions = [];
  // Sync the root entry's saved position to where we are so render's own
  // restore agrees with the re-anchor below (no flash to a stale spot first).
  const stack = state.tabStacks[state.activeTab];
  stack[0].scrollY = leftScrollTop();
  stack[0].scrollAnchor = anchor || null;

  saveState();
  _replaceNav();   // keep the current entry's scroll fresh after the reflow
  render();

  // Re-anchor after render's own double-rAF scroll restore, so our re-anchor
  // wins (same ordering Expand All relies on).
  if (anchor) {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      restoreListAnchor(anchor);
      updateStickyAll();
    }));
  }
}

/* The set of session ids that CAN be inline-expanded right now, in DATA order.
   Mirrors isExpandableSession (resolvable talks, not just non-empty talk_ids),
   so it never disagrees with what the per-session toggle considers openable. */
function expandableSessionIds() {
  return DATA.sessions
    .map(s => s.id)
    .filter(isExpandableSession);
}

/* Expand All (Sessions root only): open every inline-expandable session at
   once. The inverse of Collapse All, and it shares the same corner slot — shown
   only on the Sessions root list with at least one expandable session and none
   currently expanded (see renderTopbarExtras). Preserves the user's place: the
   list grows tall below the anchor as sessions open, so we re-anchor on the
   item that was at the top of the viewport rather than letting the view jump. */
function expandAllSessions() {
  const ids = expandableSessionIds();
  if (!ids.length) return;

  // Anchor on the current top bubble before the list reflows taller.
  const anchor = captureListAnchor();

  snapshotScroll();
  state.expandedSessions = ids;
  saveState();
  _replaceNav();   // keep the current entry's scroll fresh after the reflow
  render();

  // Re-anchor after render's own double-rAF scroll restore, so our re-anchor
  // wins (same ordering Collapse All relies on).
  if (anchor) {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      restoreListAnchor(anchor);
      updateStickyAll();
    }));
  }
}

/* Expand or collapse exactly the sessions in ONE time bucket — the per-time
   header control (see makeTimeToggle / renderTimeGrouped). `ids` are the
   expandable session ids that start at that time; if any one is currently open
   we collapse the whole bucket, otherwise we open all of them. The list reflows
   taller or shorter, so we re-anchor on the bubble that was at the top of the
   viewport — the same place-preserving dance Collapse/Expand All use. */
function toggleTimeBucketSessions(ids) {
  if (!ids || !ids.length) return;
  const open = new Set(state.expandedSessions || []);
  const anyOpen = ids.some(id => open.has(id));

  const anchor = captureListAnchor();
  snapshotScroll();
  if (anyOpen) {
    for (const id of ids) open.delete(id);
  } else {
    for (const id of ids) if (isExpandableSession(id)) open.add(id);
  }
  state.expandedSessions = [...open];

  // Keep the root entry's saved position in step with where we are, so render's
  // own restore agrees with the re-anchor below (matches Collapse All).
  const stack = state.tabStacks[state.activeTab];
  stack[0].scrollY = leftScrollTop();
  stack[0].scrollAnchor = anchor || null;

  saveState();
  _replaceNav();
  // Drop the inline-expansion connector overlay synchronously so a collapsing
  // bucket's old spine doesn't flash before the post-layout redraw.
  const svg = document.querySelector("#session-list-connectors");
  if (svg) svg.remove();
  if (applyExpansionInPlace(ids, anchor)) return;
  render();

  if (anchor) {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      restoreListAnchor(anchor);
      updateStickyAll();
    }));
  }
}

/* The compact expand/collapse button for a single time header: opens all the
   sessions competing at that time, or collapses them if any is already open.
   Returns null when the bucket holds no expandable session (so the header just
   shows its time text). */
function makeTimeToggle(ids) {
  // Always render the chevron so EVERY time-header carries it (consistent
  // alignment down the list). When a bucket has no expandable sessions — only
  // events/breaks at that time — the chevron is shown disabled (dimmed, inert)
  // rather than omitted.
  ids = ids || [];
  const disabled = ids.length === 0;
  const open = new Set(state.expandedSessions || []);
  const anyOpen = ids.some(id => open.has(id));
  const label = disabled
    ? "Nothing to expand at this time"
    : (anyOpen ? "Collapse sessions at this time"
               : "Expand all sessions at this time");
  const btn = el("button", {
    class: "th-toggle" + (disabled ? " disabled" : ""),
    title: label,
    "aria-label": label,
    html: chevronsSvg(anyOpen ? "up" : "down"),
    onclick: (e) => {
      e.stopPropagation();
      if (!ids.length) return;
      toggleTimeBucketSessions(ids);
    },
  });
  if (disabled) btn.setAttribute("aria-disabled", "true");
  // Kept for applyExpansionInPlace, which makes this button again.
  btn._bucketIds = ids;
  return btn;
}

/* Tapping a tab takes you to that section's MAIN list, in the place you last
   left it — collapsing any drill-down that tab was holding. This replaces the
   old per-tab "remembered sub-view" (a Talk detail left open under Sessions,
   etc.), which forced the user to track four independent states; the robust
   Back button can always return to a detail you came from. It does NOT collapse
   inline-expanded sessions (that's the Collapse All control's job) — only the
   navigation stack. A no-op when you're already on that tab's root. */
function switchTab(tab) {
  // On wide screens Me is permanently shown in the right pane, so the
  // left tab bar can't switch to it (the button is hidden anyway — this
  // guards programmatic / restored paths).
  if (tab === "me" && isWide()) return;
  const stack = state.tabStacks[tab];
  const drilledIn = !!(stack && stack.length > 1);
  if (tab === state.activeTab && !drilledIn) return;   // already at this root
  // A selected talk carries between the Sessions and Talks views: it stays
  // selected and scrolls to the middle of the new view (expanding its session
  // first when landing on Sessions). Resolve it BEFORE the switch so the session
  // can be pre-expanded for the new tab's render.
  const carry = _crossTabCarry(tab);
  snapshotScroll();
  _replaceNav();                 // save where we are now, so Back returns here
  state.activeTab = tab;
  if (drilledIn) stack.length = 1;   // drop to the tab's root list
  // Pin the carried item (talk or session) centered by giving the new root entry
  // a scroll anchor BEFORE render — render's own restore then centers it (sync,
  // no rAF fight).
  if (carry) _setupCarried(carry);
  _pushNav();                    // a Back/Forward-able navigation step
  saveState();
  render();
  if (!carry) {
    // The engaged keyboard selection survives the tab change ONLY if its cursor
    // item is actually on screen in the new tab; otherwise it disengages so an
    // unrelated list isn't left with a stray ring (render restores scroll
    // synchronously, so the item's position here is already settled).
    keepSelectionIfVisible();
  }
}

/* switchTab for a tap on the tab bar. Building a long list can take a
   noticeable moment on a slow phone, and until it is done nothing on screen
   has changed, so the tap looks ignored. Here the tapped tab is lit at once
   and the switch itself waits for the browser to draw that (one frame).
   A second tap before then replaces the first. The step in the browser's
   history is still made within a frame of the tap, by switchTab. */
let _tabTapped = null;
function lightTab(tab) {
  $$("#tabbar .tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
}
function switchTabSoon(tab) {
  if (tab === "me" && isWide()) return;
  if (_tabTapped === null) {
    const stack = state.tabStacks[tab];
    if (tab === state.activeTab && !(stack && stack.length > 1)) return;   // nothing to do
    requestAnimationFrame(() => setTimeout(() => {
      const t = _tabTapped;
      _tabTapped = null;
      switchTab(t);
      lightTab(state.activeTab);   // right again if the switch did nothing
    }, 0));
  }
  _tabTapped = tab;
  lightTab(tab);
}

/* Click-to-search: used by clickable institutions, author names, and
   presider name/affiliation in the detail views.

   Rather than hijacking the real Search tab (which used to clobber the
   user's typed query and frequently lost its Back button), this pushes a
   TEMPORARY, self-contained search-results view onto the CURRENT tab's own
   navigation stack — encoded as "searchresults:<query>". Consequences:

     - The real Search tab and the user's typed query are never touched.
     - Back works by ordinary stack-pop semantics, so it always returns to
       the exact Talk/Session detail the user came from.
     - Chaining click-searches (tap an institution in the results, etc.)
       just stacks more views, and Back unwinds them one at a time.

   `mode` ("name" | "text") controls match semantics for the temporary
   results: "name" does initials-robust author-name matching; "text" (the
   default) is the same substring search the real Search tab uses. */
function searchFor(query, mode) {
  query = (query || "").trim();
  if (!query) return;
  const m = (mode === "name" || mode === "affil") ? mode : "text";
  const view = "searchresults:" + m + ":" + query;
  navigate(view);
}

/* Jump to the Search tab and focus its input, selecting any existing query so
   the user can immediately overtype. Used by the Search tab button and Ctrl+F /
   Cmd+F — both gated to wide (two-pane) layouts by their callers, since on a
   single-pane (mobile) layout auto-focusing yanks the keyboard open the moment
   Search is tapped. We reset the search tab's nav stack to its root (the list
   view that renders the search box) in case it was on a pushed sub-view (e.g. a
   clicked author/affil result).

   render() builds #search-input synchronously, so we focus SYNCHRONOUSLY here
   (still inside the triggering gesture); the rAF pass re-asserts it only if the
   first focus didn't take (element not yet focusable mid layout), so it never
   steals a selection the user has already started editing. */
function focusSearch() {
  clearSelection();              // going to Find disengages keyboard selection
  snapshotScroll();
  const stack = state.tabStacks["search"];
  // Did this actually change the view? (arriving from another tab, or
  // collapsing a drilled-in Search sub-view). If so it's a Back/Forward-able
  // step; if we're already on the Search root, just re-focus, don't push.
  const changed = state.activeTab !== "search" || (stack && stack.length > 1);
  if (changed) _replaceNav();    // save where we came from (Back scroll place)
  state.activeTab = "search";
  if (stack && stack.length > 1) stack.length = 1;
  if (changed) _pushNav();
  saveState();
  render();
  const focusIt = () => {
    const input = $("#search-input");
    if (input && document.activeElement !== input) {
      input.focus();
      input.select();
    }
  };
  focusIt();
  requestAnimationFrame(focusIt);
}

/* =============================================================== */
/* events                                                           */
/* =============================================================== */

/* Keep the satisfying center-shrink on the +/- circles (.schedule-btn and
   .dh-add) without losing taps. Those buttons scale down about their center
   on :active, which slides their edges inward; a press that landed near an
   edge can end up just OUTSIDE the shrunken button, so pointerup happens off
   it and the browser fires no click — the tap is "missed".

   The fix: the instant a press STARTS on one of these buttons, capture the
   pointer to it. Pointer capture routes every subsequent pointer event — and
   crucially the synthesized click — to that button regardless of where the
   pointer actually is, so a press that began on the circle always counts even
   if the shrink moves the circle out from under a stationary finger. The
   capture is released automatically on pointerup/cancel, so nothing leaks.
   Delegated here (one listener) so it covers every button instance without
   touching the three creation sites. */
document.addEventListener("pointerdown", (e) => {
  const btn = e.target.closest(".schedule-btn, .dh-add");
  if (!btn) return;
  try { btn.setPointerCapture(e.pointerId); } catch (_) {}
}, true);

/* Ctrl+F (Windows/Linux) / Cmd+F (macOS): override the browser's native page
   find and use it to jump into our own Search. Desktop only — gated on
   isWide() because narrow/mobile layouts have no hardware keyboard and the
   chord doesn't apply. Not fired when Alt is held (avoids odd combos). */
document.addEventListener("keydown", (e) => {
  const isFind = (e.ctrlKey || e.metaKey) && !e.altKey
    && (e.key === "f" || e.key === "F");
  if (!isFind) return;
  if (typeof isWide === "function" && !isWide()) return;
  e.preventDefault();
  focusSearch();
});

/* Single-key shortcuts: S / T / F / M jump straight to Sessions / Talks /
   Find / Me; E expands or collapses all the sessions of the Sessions list; 0
   opens the selected item's menu. They fire in both layouts but NEVER while a field is focused (the
   search box, a notes textarea, any input/contenteditable) or with a modifier
   held, so typing an "s" into a note doesn't teleport you to Sessions. On a wide
   layout "f" routes through focusSearch (drops the cursor in the box, ready to
   type); "m" is a no-op there since Me is permanently shown in the right pane. */
const _TAB_KEYS = { s: "sessions", t: "talks", f: "search", m: "me" };
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const el = e.target;
  if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable))
    return;
  if (document.querySelector(".sheet-overlay")) return;   // a sheet owns the keys
  const key = (e.key || "").toLowerCase();
  // E: the Sessions list's corner button — expand all the sessions, or
  // collapse them all when any is open.
  if (key === "e") {
    if (state.activeTab !== "sessions" || currentTopView() !== "list") return;
    e.preventDefault();
    if (e.repeat) return;
    if ((state.expandedSessions || []).length) collapseAllSessions();
    else expandAllSessions();
    return;
  }
  // 0: the menu of the selected item (see openItemMenuByKey). With the map on
  // screen the key is the map's (back to the whole floor).
  if (key === "0") {
    if (_mapCtl && _mapCtl.stage.isConnected) return;
    if (e.repeat) { e.preventDefault(); return; }
    if (openItemMenuByKey()) e.preventDefault();
    return;
  }
  const tab = _TAB_KEYS[key];
  if (!tab) return;
  e.preventDefault();
  if (tab === "search" && isWide()) focusSearch();
  else switchTab(tab);
});

/* Esc behavior. Two jobs, in priority order:

   1. In the SEARCH view, Esc returns you to wherever you were before you opened
      Search (the previous tab/view) — in BOTH layouts, in a single press, even
      straight from the focused Find box. "Before" is the prior browser-history
      entry (_navIdx) or, if you've drilled into a Search sub-view, that stack
      step. We stopImmediatePropagation so the wide-layout bubble-nav Esc handler
      below doesn't ALSO fire a Back and double-step. Skipped when: focus is in a
      NON-search field (e.g. a note inside a Search sub-view — Esc should just
      drop focus there); an engaged keyboard selection or suggestion pill is up
      (let the wide handler clear that first); a modal sheet owns the keys; or
      there's simply nowhere to go back to (Search was the entry point).

   2. Otherwise, Esc inside any text field (a notes textarea, etc.) just drops
      focus out of it — without the native type=search "clear". Both layouts. */
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const el = e.target;
  const inField = !!(el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA"
                            || el.isContentEditable));
  const inSearchInput = !!(el && el.id === "search-input");

  if (state.activeTab === "search"
      && (inSearchInput || !inField)
      && !_selActive && _selPillIdx < 0
      && !document.querySelector(".sheet-overlay")
      && (_navIdx > 0 || canGoBack())) {
    e.preventDefault();
    e.stopImmediatePropagation();        // we own this Esc — no double-Back
    if (inSearchInput) el.blur();         // drop focus before the view rebuilds
    triggerBack(false);
    return;
  }

  if (inField) {
    e.preventDefault();
    el.blur();
  }
});

/* Ctrl/Cmd+Z undoes the last schedule add/remove (a bulk →/← undoes as one);
   Ctrl/Cmd+Y redoes it. Both layouts. Skipped while typing in a field so the
   browser's own text undo/redo still works there. */
document.addEventListener("keydown", (e) => {
  if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
  const k = (e.key || "").toLowerCase();
  if (k !== "z" && k !== "y") return;
  const el = e.target;
  if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable))
    return;
  e.preventDefault();
  if (k === "z") undoSchedule();
  else redoSchedule();
});

/* =============================================================== */
/* keyboard bubble navigation (two-pane / wide layouts only)        */
/* =============================================================== */

/* Selection state for keyboard nav (wide layouts only):
     _selIds      — Set of selected LEFT-pane (#content) item ids. A selectable
                    item is a list/child .bubble (data-bubble-id) OR a Talk/
                    Session detail's own header card (.detail-head, data-detail-
                    id, the "main bubble"). Every member gets the ring. Usually a
                    single item; Ctrl/Shift gestures build a multi-selection.
     _selCursorId — the active item: the moving end for Shift+↑/↓ and the
                    single-item target for Space/Enter's tap-or-hold.
     _selAnchorId — the fixed end of a Shift+↑/↓ range (where it began).
     _selPillIdx  — index of the selected search-suggestion pill in
                    #search-suggest, or -1. Pills exist only on the Search root,
                    so this resets whenever that row is gone.
     _selActive   — whether the user has actually ENGAGED keyboard selection. The
                    ring stays hidden until this is true. Mouse clicks / Back set
                    only a "pre-selection" (the cursor) WITHOUT engaging; the
                    first arrow / Space-Enter / →←  / Ctrl-click / Ctrl+A turns it
                    on. Esc and switching tabs turn it back off. So clicking
                    around with the mouse never paints a (distracting) ring. */
let _selIds      = new Set();
let _selCursorId = null;
let _selAnchorId = null;
let _selPillIdx  = -1;
let _selActive   = false;
/* While the Space bar is held down on a selected bubble: { id, detailView,
   fired, timer }. A quick release taps; holding past _KEY_LP_MS long-presses
   into the standalone detail. Mirrors the pointer long-press in makeBubble. */
let _spaceHold   = null;
const _KEY_LP_MS = 500;

/* Every selectable item in the LEFT pane, in document order: a detail's main
   header first (when present), then the list/child bubbles. */
function navItems() {
  return [...document.querySelectorAll(
    "#content .detail-head[data-detail-id], #content .bubble[data-bubble-id], "
    + "#content [data-navkey]")];
}
/* The key identifying a navigable element: a real schedule id for bubbles/detail
   headers, or a synthetic "author:N" / "inst:N" for the in-detail text targets. */
function itemId(elc) {
  return elc.dataset.navkey != null ? elc.dataset.navkey
       : elc.dataset.bubbleId != null ? elc.dataset.bubbleId
       : elc.dataset.detailId;
}
/* Can this element be added to / removed from the schedule (a real session/talk
   bubble or detail header)? Authors and affiliations cannot. */
function isSchedulable(elc) {
  return !!elc && (elc.dataset.bubbleId != null || elc.dataset.detailId != null);
}
/* Group the linear nav items into ROWS for ↑/↓ movement. Only consecutive
   AUTHOR targets collapse into one row (authors render horizontally on a single
   line, so ←/→ moves within them and ↑/↓ steps OVER the whole group). Every
   other item — including each affiliation pill — is its own row: the
   institutions list renders VERTICALLY (one per line), so ↑/↓ should step from
   one institution to the next, not ←/→. So a Talk detail reads:
   [header] → [authors] → [inst 1] → [inst 2] → … → [session]. */
function navRows() {
  const rows = [];
  let curType = null, curRow = null;
  for (const elc of navItems()) {
    const key = itemId(elc) || "";
    const type = key.startsWith("author:") ? "author" : null;
    if (type !== null && type === curType) curRow.push(elc);
    else { curRow = [elc]; rows.push(curRow); curType = type; }
  }
  return rows;
}
function cursorItemEl() {
  if (_selCursorId == null) return null;
  return navItems().find(elc => itemId(elc) === _selCursorId) || null;
}
function searchPills() {
  return [...document.querySelectorAll("#search-suggest .suggest-bubble")];
}

/* Paint the selection onto the live DOM: a ring on every item in _selIds (or the
   active suggestion pill). Idempotent — run after every render and on each
   selection change. Paints NOTHING until keyboard selection is engaged
   (_selActive) — a mouse-only pre-selection stays invisible. The pill index
   resets when its row is gone. Never rings on narrow (keyboard nav is wide),
   but for items selected by a hold (see pickStart). */
function applySelection() {
  document.querySelectorAll(
    "#content .bubble.selected, #content .detail-head.selected, "
    + "#content [data-navkey].selected, .suggest-bubble.selected"
  ).forEach(b => b.classList.remove("selected"));
  // The top bar says how many a hold has selected (see pickStart).
  pickRedraw();
  if (!(isWide() || _pick) || !_selActive) return;
  if (_selPillIdx >= 0) {
    const pills = searchPills();
    if (_selPillIdx < pills.length) pills[_selPillIdx].classList.add("selected");
    else _selPillIdx = -1;
    return;
  }
  if (!_selIds.size) return;
  for (const elc of navItems()) {
    if (_selIds.has(itemId(elc))) elc.classList.add("selected");
  }
}

/* Replace the whole selection with a single item — the normal single-select used
   by a plain click, a plain arrow move, search nav, and detail entry. Resets the
   cursor and the Shift-range anchor onto it. */
function setBubbleSelection(id, opts = {}) {
  _selIds = new Set(id == null ? [] : [id]);
  _selCursorId = id;
  _selAnchorId = id;
  _selPillIdx = -1;
  applySelection();
  if (opts.scroll && id != null) {
    const elc = cursorItemEl();
    if (elc) elc.scrollIntoView({ block: "nearest" });
  }
}
function setPillSelection(idx) {
  _selPillIdx = idx;
  _selIds = new Set();
  _selCursorId = null;
  _selAnchorId = null;
  applySelection();
  const pills = searchPills();
  if (pills[idx]) pills[idx].scrollIntoView({ block: "nearest" });
}
function clearSelection() {
  _selIds = new Set();
  _selCursorId = null;
  _selAnchorId = null;
  _selPillIdx = -1;
  _selActive = false;        // back to "nothing engaged" — no ring
  applySelection();
}

/* ---- A selection made by holding ---------------------------------------
   A hold on a bubble of the list (or a right-click) opens its menu, and it
   also selects the bubble. A tap on that bubble with its menu open lets
   it go; one on another bubble puts the menu away and selects that one
   too. From then until nothing is selected any more, a
   tap on a bubble selects it too, or lets it go, instead of opening it; and
   the top bar shows, where its title is, an x with the number selected,
   and in its corner a menu of what can be done to them all (see
   renderTopbarExtras, openPickMenu). The x lets them all go, and so does
   Back. A line of a bubble's own menu acts
   on that bubble alone and takes it out of the selection.

   The selection is the keyboard's (_selIds), so on a wide screen the two
   are one: Ctrl+A or a Shift range, then a right-click on one of them,
   brings up the menu for them all. Two or more selected with the keys show
   in the top bar the same way (pickShown), with the same menu; a click on
   a bubble still opens it there, as a tap does only after a hold.

   _pick — { tab, view }: the list this was started in. Leaving it ends it. */

/* The selected sessions and talks (not an author's name or an affiliation,
   which the keyboard can also be on). */
function pickIds() {
  return [..._selIds].filter(id => talkMap[id] || sessionMap[id]);
}
/* Whether items are selected by a hold. Ends it where its list has been
   left, or nothing is selected any more. */
function pickAlive() {
  if (!_pick) return false;
  if (_pick.tab === state.activeTab && _pick.view === currentTopView()
      && _selActive && pickIds().length) return true;
  _pick = null;
  // A phone has no selection but this one; so nothing is left of it.
  if (!isWide() || !_selIds.size) {
    _selIds = new Set();
    _selCursorId = null; _selAnchorId = null;
    _selActive = false;
  }
  return false;
}
/* Whether the top bar shows the selection (its number, and the menu for
   them all): for items selected by a hold, and on a wide screen for two or
   more selected with the keyboard or Ctrl-clicks. One item under the
   keyboard is only where the keys are, and leaves the bar as it is. */
function pickShown() {
  if (pickAlive()) return true;
  return isWide() && _selActive && _selPillIdx < 0 && pickIds().length >= 2;
}
/* Draw the top bar's corner again if what it says of the selection is out
   of date (run by applySelection, so after every change and every redraw). */
function pickRedraw() {
  const now = pickShown() ? String(pickIds().length) : "";
  if (now !== _pickDrawn && $("#topbar-extra")) {
    renderTopbarExtras(state.activeTab, { view: currentTopView() });
  }
}
function pickStart(id) {
  // What the keyboard had selected stays only if the hold was on part of it.
  if (!pickAlive() && !(_selActive && _selIds.has(id))) _selIds = new Set();
  _selIds.add(id);
  _selCursorId = id; _selAnchorId = id; _selPillIdx = -1;
  _selActive = true;
  _pick = { tab: state.activeTab, view: currentTopView() };
  applySelection();
}
/* The hold (or right-click) that has just opened a menu: on a bubble of the
   list it selects the bubble. Not on the card at the head of a talk's or
   session's own page, nor in the wide screen's schedule pane. */
function pickHeld(t) {
  const b = t.btn.closest(".bubble[data-bubble-id]");
  if (b && b.closest("#content")) pickStart(t.item.id);
}
function pickToggle(id) {
  if (_selIds.has(id)) {
    _selIds.delete(id);
    if (_selCursorId === id) { _selCursorId = null; _selAnchorId = null; }
  } else {
    _selIds.add(id);
    _selCursorId = id; _selAnchorId = id;
  }
  applySelection();
}
/* A line of the bubble's own menu was used: that bubble is done with. */
function pickDrop(id) {
  if (pickAlive() && _selIds.has(id)) pickToggle(id);
}
/* The sessions among `ids` that the list on screen opens in place, whether
   they are all open, and how to open or close them all: the Sessions list,
   the Me schedule and a search's results each keep their own. Null where
   the list has none. */
function pickExpandable(ids) {
  const tab = state.activeTab, v = currentTopView();
  let sess = ids.filter(id => sessionMap[id] && isExpandableSession(id));
  let isOpen, setAll;
  if (v.startsWith("searchresults:") || (tab === "search" && v === "list")) {
    isOpen = (id) => _findOpen.ids.has(id);
    setAll = (open) => {
      for (const id of sess) if (isOpen(id) !== open) toggleFindSession(id);
    };
  } else if (tab === "sessions" && v === "list") {
    isOpen = isSessionExpanded;
    // Opens them all unless all are open (see toggleExpandSessions).
    setAll = () => toggleExpandSessions(sess);
  } else if (tab === "me" && v === "list") {
    sess = sess.filter(id => state.schedule.includes(id));
    isOpen = (id) => (state.meExpandedSessions || []).includes(id);
    setAll = (open) => {
      const set = new Set(state.meExpandedSessions || []);
      for (const id of sess) { if (open) set.add(id); else set.delete(id); }
      state.meExpandedSessions = [...set];
      saveState();
      rerenderPreservingAnchor();
    };
  } else {
    return null;
  }
  if (!sess.length) return null;
  const open = sess.every(isOpen);
  return { open, toggle: () => setAll(!open) };
}
/* Hide every one of `items`, or show them all again, and let them go. */
function pickHide(items, on) {
  const done = [];
  for (const it of items) {
    if (isHiddenId(it.id) !== on) { setHidden(it.id, on); done.push(it.id); }
  }
  const n = done.length;
  clearSelection();
  flashToast(on ? (n === 1 ? "Hidden (can be unhidden from Me)"
                           : `${n} hidden (can be unhidden from Me)`)
                : (n === 1 ? "No longer hidden." : `${n} no longer hidden.`),
             on && n ? () => unhideAgain(done) : null);
  rerenderPreservingAnchor();
}
/* The menu of the selected items, under the top bar's dots (`btn`): open
   the selected sessions in place where the list can, add them all to the
   schedule or take them all off it, and hide them all. It is put away, and
   worked with the keys, as a bubble's own menu is (see openAddMenu). */
function openPickMenu(btn) {
  closeAddMenu();
  const ids = pickIds();
  if (!ids.length) return;
  const line = (svg, text, fn) => el("button", {
    type: "button",
    onclick: (e) => { e.stopPropagation(); closeAddMenu(); fn(); },
  }, [el("span", { html: svg, style: "display:inline-flex" }), text]);
  const ex = pickExpandable(ids);
  const allOn = ids.every(isOnSchedule);
  // A talk hidden with its session is shown again from the session.
  const own = ids.map(id => talkMap[id] || sessionMap[id])
                 .filter(it => !hiddenHow(it).viaSession);
  const allHidden = own.length > 0 && own.every(it => isHiddenId(it.id));
  const menu = el("div", { class: "add-menu", role: "menu" }, [
    ex ? line(chevronsSvg(ex.open ? "up" : "down", true),
              ex.open ? "Collapse selected" : "Expand selected", ex.toggle) : null,
    line(allOn ? MINUS_SVG : PLUS_SVG, allOn ? "Remove selected" : "Add selected",
         () => { setScheduledMany(ids, !allOn); clearSelection(); }),
    own.length ? line(allHidden ? EYE_SVG : EYE_OFF_SVG,
                      allHidden ? "Unhide selected" : "Hide selected",
                      () => pickHide(own, !allHidden)) : null,
  ]);
  _addMenuAt = Date.now();
  _addMenu = el("div", {
    class: "add-menu-backdrop",
    oncontextmenu: (e) => e.preventDefault(),
  }, menu);
  document.body.appendChild(_addMenu);
  // Under the dots, its right edge on theirs.
  const r = btn.getBoundingClientRect(), m = menu.getBoundingClientRect();
  menu.style.left = Math.max(8, Math.min(r.right, window.innerWidth - 8) - m.width) + "px";
  menu.style.top = (r.bottom + 6) + "px";
}
/* Add every one of `ids` to the schedule, or take them all off it, as one
   step for undo. */
function setScheduledMany(ids, add) {
  beginUndoBatch();
  try {
    withDeferredRefresh(() => {
      for (const id of ids) {
        // A talk of a scheduled session is already on the schedule (adding
        // is a no-op); removing takes it out of the session, like its − button.
        const already = isOnSchedule(id);
        if (add && !already) toggleScheduled(id);
        else if (!add && already) toggleOnSchedule(id);
      }
    });
  } finally { endUndoBatch(); }
}

/* Ctrl/Cmd-click: change the selection WITHOUT interacting with the bubble.
   Plain Ctrl-click selects just this item (or deselects it if it was already
   selected), and becomes the anchor. Ctrl+Shift-click selects the contiguous run
   from that anchor to this item — like Shift-clicking text — leaving the anchor
   put so further Ctrl+Shift-clicks redraw the range from the same start. */
function ctrlClickItem(id, range) {
  if (range) {                          // Ctrl+Shift: select the run from the anchor
    const items = navItems();
    const anchor = _selAnchorId != null ? _selAnchorId : id;
    _selAnchorId = anchor;
    _selCursorId = id;
    selectRange(items, anchor, id);
  } else if (_selIds.has(id)) {         // Ctrl: already selected → deselect it
    _selIds.delete(id);
    _selCursorId = null;
    _selAnchorId = null;
  } else {                              // Ctrl: select just this one (the new anchor)
    _selIds = new Set([id]);
    _selCursorId = id;
    _selAnchorId = id;
  }
  _selPillIdx = -1;
  _selActive = true;                    // a Ctrl-click is an explicit keyboard-style engage
  applySelection();
}

/* Set _selIds to the contiguous run of items between the anchor and cursor ids
   (inclusive), in current document order — the Shift+↑/↓ range. */
function selectRange(items, anchorId, cursorId) {
  const ids = items.map(itemId);
  let a = ids.indexOf(anchorId), b = ids.indexOf(cursorId);
  // In a windowed list the row the range started on may no longer be drawn:
  // take the range from the list's own order.
  const w = (a < 0 || b < 0) ? winLive() : null;
  if (w && w.index.has(anchorId) && w.index.has(cursorId)) {
    const i = w.index.get(anchorId), j = w.index.get(cursorId);
    _selIds = new Set(w.items.slice(Math.min(i, j), Math.max(i, j) + 1).map(it => it.id));
    return;
  }
  if (a < 0 || b < 0) { _selIds = new Set(cursorId == null ? [] : [cursorId]); return; }
  if (a > b) { const tmp = a; a = b; b = tmp; }
  _selIds = new Set(ids.slice(a, b + 1));
}

/* Expand-or-collapse every selectable Session in `ids` in one render (the
   multi-selection Space/Enter action). Biased toward expand: if any are still
   collapsed, expand all; if all are already open, collapse all. */
function toggleExpandSessions(ids) {
  const expandable = ids.filter(isExpandableSession);
  if (!expandable.length) return;
  const set = new Set(state.expandedSessions || []);
  const allOpen = expandable.every(id => set.has(id));
  for (const id of expandable) { if (allOpen) set.delete(id); else set.add(id); }
  snapshotScroll();
  state.expandedSessions = [...set];
  saveState();
  const svg = document.querySelector("#session-list-connectors");
  if (svg) svg.remove();
  if (!applyExpansionInPlace(expandable)) render();
}
/* Leaving a Talk/Session detail via Back: the bubble that opened it becomes the
   cursor so it's re-selected in whatever list/detail we return to. Does NOT touch
   the engaged flag — a keyboard Back (Esc) stays engaged so the ring follows to
   the origin, while the mouse Back button disengages it itself. No-op off a
   Talk/Session detail. */
function selectOriginOnBack() {
  if (!isWide()) return;
  const v = currentTopView();
  let id = null;
  if (v.startsWith("talk:")) id = v.slice(5);
  else if (v.startsWith("session:")) id = v.slice(8);
  if (id != null) { _selIds = new Set([id]); _selCursorId = id; _selAnchorId = id; _selPillIdx = -1; }
}
/* Move focus back into the Search box and select its text (so the next
   keystroke overtypes). Drops any pill/bubble cursor. */
function focusSearchBox() {
  clearSelection();
  const i = $("#search-input");
  if (i) { i.focus(); i.select(); }
}
/* Select the topmost search result (the first result bubble), if any. */
function selectFirstResult() {
  const items = navItems();
  if (items.length) setBubbleSelection(itemId(items[0]), { scroll: true });
}
/* Index of the first/last item to grab when an arrow is pressed with nothing
   selected. Prefer the first/last item that's FULLY inside the #content viewport,
   so selecting it doesn't trigger a little scroll to reveal a partly-cut edge
   item. Fall back to the first/last partially-visible item only when nothing fits
   wholly (e.g. an item taller than the viewport). */
function _firstVisibleItemIdx(items) {
  const c = $("#content").getBoundingClientRect();
  let firstPartial = -1;
  for (let i = 0; i < items.length; i++) {
    const r = items[i].getBoundingClientRect();
    if (!(r.bottom > c.top + 1 && r.top < c.bottom - 1)) continue;   // not in view at all
    if (firstPartial < 0) firstPartial = i;
    if (r.top >= c.top - 1 && r.bottom <= c.bottom + 1) return i;     // fully visible
  }
  return firstPartial >= 0 ? firstPartial : 0;
}
function _lastVisibleItemIdx(items) {
  const c = $("#content").getBoundingClientRect();
  let lastPartial = -1;
  for (let i = items.length - 1; i >= 0; i--) {
    const r = items[i].getBoundingClientRect();
    if (!(r.bottom > c.top + 1 && r.top < c.bottom - 1)) continue;
    if (lastPartial < 0) lastPartial = i;
    if (r.top >= c.top - 1 && r.bottom <= c.bottom + 1) return i;
  }
  return lastPartial >= 0 ? lastPartial : items.length - 1;
}
/* Is `el` (partially) within the #content viewport right now? */
function _itemInView(el) {
  const c = $("#content");
  if (!c || !el) return false;
  const cr = c.getBoundingClientRect();
  const r = el.getBoundingClientRect();
  return r.bottom > cr.top + 1 && r.top < cr.bottom - 1;
}
/* After a tab change: keep the engaged selection iff its cursor item is on
   screen in the freshly rendered tab; otherwise disengage entirely. */
function keepSelectionIfVisible() {
  if (!_selActive) return;
  const el = cursorItemEl();
  if (el && _itemInView(el)) applySelection();
  else clearSelection();
}

/* Switching between the Sessions and Talks views carries the engaged selection
   to where it lives in the destination list, centered. Returns { kind, id } or
   null. The destination decides what can be carried:
     • Talks list shows only talks  → carry the topmost selected TALK.
     • Sessions list shows sessions AND (when expanded) talks → carry the topmost
       selected SESSION if any, else the topmost TALK (pre-expanding its session
       so the talk will actually render).
   Null when the rule doesn't apply (not wide, nothing engaged, nothing of the
   right kind selected, or it isn't a Sessions↔Talks switch). */
function _crossTabCarry(newTab) {
  if (!isWide()) return null;
  const isList = (t) => t === "sessions" || t === "talks";
  if (!isList(newTab)) return null;
  const v = currentTopView();
  const inDetail = v.startsWith("talk:") || v.startsWith("session:");
  const inSearchResults = v.startsWith("searchresults:")
    || (state.activeTab === "search" && v === "list");
  // Carry from a Sessions/Talks list, any session/talk DETAIL (on any tab), or a
  // search-results list — anywhere a session/talk bubble can be engaged.
  if (!isList(state.activeTab) && !inDetail && !inSearchResults) return null;
  // What to carry: the engaged selection if there is one; otherwise, on a detail,
  // the detail's own session/talk — so simply VIEWING it carries it across.
  let sel;
  if (_selActive && _selIds.size) sel = [..._selIds];
  else if (inDetail) sel = [v.startsWith("talk:") ? v.slice(5) : v.slice(8)];
  else return null;
  const topBy = (ids, map) => {
    const xs = ids.filter(id => map[id]);
    if (!xs.length) return null;
    xs.sort((a, b) => cmpTs(map[a].start_ts, map[b].start_ts));
    return xs[0];
  };
  if (newTab === "sessions") {
    const sess = topBy(sel, sessionMap);
    if (sess) return { kind: "session", id: sess };
    const talk = topBy(sel, talkMap);
    if (talk) {
      const sid = talkMap[talk].session_id;
      if (sid && isExpandableSession(sid) && !isSessionExpanded(sid)) {
        state.expandedSessions = [...(state.expandedSessions || []), sid];
        saveState();
      }
      return { kind: "talk", id: talk };
    }
    return null;
  }
  const talk = topBy(sel, talkMap);
  if (talk) return { kind: "talk", id: talk };
  // No talk to carry, but a SESSION is selected → highlight its FIRST talk in the
  // Talks list (sessions themselves don't appear there).
  const sess = topBy(sel, sessionMap);
  if (sess) {
    const first = _firstTalkOfSession(sess);
    if (first) return { kind: "talk", id: first };
  }
  return null;
}

/* Earliest-starting talk of a session, or null. */
function _firstTalkOfSession(sid) {
  const s = sessionMap[sid];
  const ids = s && Array.isArray(s.talk_ids) ? s.talk_ids : [];
  const talks = ids.map(id => talkMap[id]).filter(Boolean);
  if (!talks.length) return null;
  talks.sort((a, b) => cmpTs(a.start_ts, b.start_ts));
  return talks[0].id;
}

/* Collapse the selection to the carried item and set up the new root view so
   that render() restores its scroll with the item in the vertical middle. We do
   this via a scroll ANCHOR (offset = half the viewport) rather than a post-render
   scroll, so render's own restore — which runs synchronously — does the centering
   and nothing fights it. Must be called after state.activeTab is the new tab and
   its stack is at root, but before render(). */
function _setupCarried(carry) {
  const id = carry.id;
  _selIds = new Set([id]);
  _selCursorId = id; _selAnchorId = id; _selPillIdx = -1;
  _selActive = true;   // carrying from a detail engages the ring even if it wasn't
  const c = $("#content");
  const ch = c ? c.clientHeight : 600;
  // A talk anchors against its parent session as fallback; a session is its own
  // bubble (no parent session id needed).
  const sid = carry.kind === "talk" ? ((talkMap[id] && talkMap[id].session_id) || "") : "";
  const stack = state.tabStacks[state.activeTab];
  const top = stack[stack.length - 1];
  // restoreListAnchor pins the item's TOP to `offset`; ≈ half-viewport (minus
  // ~half a bubble) puts its middle near the viewport middle.
  top.scrollAnchor = { id, sessionId: sid, offset: Math.max(0, ch / 2 - 28), fallbacks: [] };
  top.scrollY = 0;
}

/* Keyboard item navigation — wide (two-pane) layouts only:
     ↑/↓        move the single cursor (first press with nothing selected grabs
                the top/bottom item on screen)
     Shift+↑/↓  extend a contiguous selection from the anchor, like Shift in a
                text field
     Space/Enter  one item: tap activates (session expands / talk opens), hold
                  long-presses into the detail. Multi-selection: if any selected
                  are Sessions, expand/collapse them all
     →/←        add (→) / remove (←) the schedule for EVERY selected item
     0          the menu of the item the selection is on (a right-click's menu);
                ↑/↓ and Enter work it, 0 or Esc puts it away
     Esc        drilled-in views (talk/session detail, click-search results) →
                Back; a root list → clears the selection

   Entering a Talk/Session detail selects its header (the "main bubble"), and the
   arrows walk its child bubbles; Back from it re-selects the bubble that opened
   it (see render() / Back paths). Ctrl/Ctrl+Shift CLICK (in makeBubble) build the
   multi-selection with the mouse without interacting.

   On the Search root there's an extra row of suggestion pills between the search
   box and the results: ↓ from the box drops onto the first pill (or, with no
   pills, the first result); ←/→ move between pills; ↓ from a pill (or ↑ from the
   top result) crosses into the results; ↑ from a pill (or, with no pills, from
   the top result) returns to the box with its text selected; Space/Enter runs a
   pill. Typing in the search box / notes is otherwise never hijacked, and an
   open modal sheet keeps the keys. */
document.addEventListener("keydown", (e) => {
  if (!isWide()) return;

  // Ctrl/Cmd+A selects every item in the current list — unless you're typing in
  // a field (let it select the field's text instead) or a sheet is open.
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "a" || e.key === "A")) {
    const f = e.target;
    if (f && (f.tagName === "INPUT" || f.tagName === "TEXTAREA" || f.isContentEditable)) return;
    if (document.querySelector(".sheet-overlay")) return;
    const items = navItems();
    if (!items.length) return;
    e.preventDefault();
    _selIds = new Set(items.map(itemId));
    _selAnchorId = itemId(items[0]);
    _selCursorId = itemId(items[items.length - 1]);
    _selPillIdx = -1;
    _selActive = true;
    applySelection();
    return;
  }

  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (document.querySelector(".sheet-overlay")) return;   // a sheet owns the keys

  const t = e.target;
  const inSearchInput = !!(t && t.id === "search-input");
  if (!inSearchInput && t &&
      (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable))
    return;

  const searchRoot = state.activeTab === "search" && currentTopView() === "list";

  // Focus is in the Search box: only a plain ArrowDown is ours (drop into the
  // pills, or the first result when there are none). Everything else types
  // (Shift+↓ stays an ordinary text selection).
  if (inSearchInput) {
    if (searchRoot && e.key === "ArrowDown" && !e.shiftKey) {
      e.preventDefault();
      t.blur();
      _selActive = true;
      if (searchPills().length) setPillSelection(0);
      else selectFirstResult();
    }
    return;
  }

  // A suggestion pill is selected (Search root).
  if (searchRoot && _selPillIdx >= 0) {
    const pills = searchPills();
    switch (e.key) {
      case "ArrowRight": e.preventDefault(); setPillSelection(Math.min(_selPillIdx + 1, pills.length - 1)); return;
      case "ArrowLeft":  e.preventDefault(); setPillSelection(Math.max(_selPillIdx - 1, 0)); return;
      case "ArrowDown":  e.preventDefault(); selectFirstResult(); return;
      case "ArrowUp":    e.preventDefault(); focusSearchBox(); return;
      case " ": case "Spacebar": case "Enter":
        e.preventDefault();
        if (pills[_selPillIdx]) pills[_selPillIdx].click();
        return;
      case "Escape":     e.preventDefault(); clearSelection(); return;
      default: return;
    }
  }

  switch (e.key) {
    case "Escape": {
      e.preventDefault();
      if (canGoBack()) triggerBack(true);   // keyboard Back keeps the ring
      else clearSelection();
      return;
    }
    case "ArrowDown":
    case "ArrowUp": {
      // A windowed list: draw the rows for where the last key press left
      // the list before looking for the next row, or a fast run of presses
      // reaches the last drawn row and stops there.
      winSync();
      const items = navItems();
      if (!items.length) {
        // Empty result list on the Search root: ↑ returns to the box.
        if (searchRoot && e.key === "ArrowUp") { e.preventDefault(); focusSearchBox(); }
        return;
      }
      e.preventDefault();
      _selActive = true;        // arrow nav engages the (visible) selection
      const dir = e.key === "ArrowDown" ? 1 : -1;
      const cur = cursorItemEl();
      if (!cur) {   // nothing selected yet: grab the visible top/bottom item
        const idx = dir > 0 ? _firstVisibleItemIdx(items) : _lastVisibleItemIdx(items);
        setBubbleSelection(itemId(items[idx]), { scroll: true });
        return;
      }
      let idx = items.indexOf(cur);
      // A plain ↑ at the top item on the Search root rises into the pills (or
      // box). A Shift-range never leaves the result list.
      if (!e.shiftKey && searchRoot && e.key === "ArrowUp" && idx === 0) {
        if (searchPills().length) setPillSelection(0);
        else focusSearchBox();
        return;
      }
      if (e.shiftKey) {                         // extend a contiguous range (linear)
        idx = Math.max(0, Math.min(items.length - 1, idx + dir));
        const newId = itemId(items[idx]);
        if (_selAnchorId == null) _selAnchorId = itemId(cur);
        _selCursorId = newId;
        selectRange(items, _selAnchorId, newId);
        applySelection();
        items[idx].scrollIntoView({ block: "nearest" });
        return;
      }
      // Plain move steps by ROW: in a Talk detail the author group is a single
      // stop (←/→ moves within it), but each institution is its own row, so ↓
      // goes header → authors → inst 1 → inst 2 → … → session; everywhere else
      // each row is one item, i.e. the old item-by-item behaviour.
      const rows = navRows();
      let ri = rows.findIndex(r => r.includes(cur));
      if (ri < 0) ri = 0;
      ri = Math.max(0, Math.min(rows.length - 1, ri + dir));
      setBubbleSelection(itemId(rows[ri][0]), { scroll: true });
      return;
    }
    case " ":
    case "Spacebar":                         // "Spacebar" for legacy Edge
    case "Enter": {                          // Enter mirrors Space exactly
      // Multi-selection: if any selected item is a Session, expand/collapse them
      // all (no single-item tap/hold). With no Sessions selected there's nothing
      // to expand — use →/← to bulk add/remove instead.
      if (_selIds.size > 1) {
        e.preventDefault();
        if (e.repeat) return;
        _selActive = true;
        const sessions = navItems().filter(elc =>
          elc.classList.contains("bubble") && elc.dataset.kind === "session"
          && _selIds.has(itemId(elc))).map(itemId);
        if (sessions.length) toggleExpandSessions(sessions);
        return;
      }
      const cur = cursorItemEl();
      if (!cur) return;                      // nothing selected: let the key act normally
      e.preventDefault();                    // never scroll while an item is selected
      if (e.repeat) return;                  // auto-repeat while held: hold timer runs
      if (!cur.classList.contains("bubble")) {
        if (cur.classList.contains("detail-head")) {
          // The detail's own header — Space/Enter goes Back (keeping the keyboard
          // selection engaged, like Esc).
          if (canGoBack()) triggerBack(true);
        } else {
          // An author name or affiliation pill — activate it (runs its search).
          _selActive = true;
          cur.click();
        }
        return;
      }
      _selActive = true; applySelection();   // engage now so the ring shows on press
      // Press begins. A quick release taps (keyup → click: session expands inline
      // / talk opens); holding past the threshold instead long-presses into the
      // standalone detail — so a held Space/Enter on a session reaches Session
      // detail, not the inline expand a tap does. Mirrors makeBubble's long-press.
      const id = itemId(cur);
      const kind = cur.dataset.kind;
      const detailView = kind === "talk" ? `talk:${id}` : `session:${id}`;
      const exp = kind !== "talk" && isExpandableSession(id);
      const empty = kind !== "talk" && !exp;
      if (_spaceHold) clearTimeout(_spaceHold.timer);
      _spaceHold = { id, kind, detailView, exp, empty, fired: false, timer: 0 };
      _spaceHold.timer = setTimeout(() => {
        if (!_spaceHold) return;
        _spaceHold.fired = true;
        // Keyboard has no position: a held key stands for a press on the
        // row, so it opens detail (see bubblePressAction).
        navigate(_spaceHold.detailView);
      }, _KEY_LP_MS);
      return;
    }
    case "ArrowRight":
    case "ArrowLeft": {
      const cur = cursorItemEl();
      // In-detail text targets (authors, affiliation pills) aren't schedulable,
      // so ←/→ moves within their row instead of touching the schedule. The
      // author group is multi-item (←/→ steps between names); an institution
      // pill is its own single-item row, so ←/→ is a no-op there (use ↑/↓).
      if (cur && !isSchedulable(cur)) {
        e.preventDefault();
        _selActive = true;
        const row = navRows().find(r => r.includes(cur)) || [cur];
        let i = row.indexOf(cur) + (e.key === "ArrowRight" ? 1 : -1);
        i = Math.max(0, Math.min(row.length - 1, i));
        setBubbleSelection(itemId(row[i]), { scroll: true });
        return;
      }
      // Otherwise: add (→) / remove (←) the schedule for EVERY selected item.
      // Filter out any non-schedulable keys (author:/inst:) defensively.
      const ids = (_selIds.size ? [..._selIds] : (cur ? [_selCursorId] : []))
        .filter(id => !String(id).startsWith("author:") && !String(id).startsWith("inst:"));
      if (!ids.length) return;
      e.preventDefault();
      _selActive = true;        // →/← engages and shows the ring on the item(s)
      // The whole bulk change is one undo transaction.
      setScheduledMany(ids, e.key === "ArrowRight");
      // toggleScheduled does targeted updates on wide (items survive), so
      // re-assert the rings rather than relying on a full re-render.
      applySelection();
      return;
    }
  }
});

/* Releasing Space/Enter completes a keyboard press: if the long-press timer
   hasn't fired yet it was a tap, so activate normally (session expands inline,
   talk opens); if it already fired, the detail was opened on hold — do nothing.
   _spaceHold is only ever set by the wide-gated keydown above, so this is inert
   on narrow / in inputs. */
document.addEventListener("keyup", (e) => {
  if (e.key !== " " && e.key !== "Spacebar" && e.key !== "Enter") return;
  if (!_spaceHold) return;
  e.preventDefault();
  const hold = _spaceHold;
  clearTimeout(hold.timer);
  _spaceHold = null;
  if (hold.fired) return;                  // the hold already acted
  // A quick tap stands for a press on the handle: it opens a session's
  // talks, and goes to detail where there is nothing to open (see
  // bubblePressAction).
  const act = bubblePressAction(hold.kind === "talk", hold.exp, hold.empty, true);
  if (act === "expand") toggleSessionExpanded(hold.id);
  else navigate(hold.detailView);
});

// Route the in-app Back button through history so it and the device/browser
// Back/Forward stay in sync (history.back() -> popstate -> restore the previous
// snapshot, and a Forward can redo it). Only call history.back() when we own an
// entry behind us; otherwise (e.g. restored state with no seeded entry) pop
// directly so the button can never accidentally leave the app.
document.querySelectorAll(".bar-dt").forEach(box => {
  box.querySelector(".tb-toggle").addEventListener("click", (e) => {
    e.stopPropagation();
    const from = box._timeRow && box._timeRow.querySelector(":scope > .th-toggle");
    if (from) from.click();
    requestAnimationFrame(updateStickyAll);
  });
});

$("#back-btn").addEventListener("click", () => {
  // With items selected by a hold, Back lets them go and stays where it
  // is, as the device's Back does (see the popstate handler).
  if (pickAlive()) { clearSelection(); return; }
  // The mouse Back affordance disengages the keyboard selection (no ring).
  triggerBack(false);
});
// Only the LEFT tab bar's buttons switch tabs. The right pane's Me button
// is permanently active and inert (Me is always shown there on wide).
// On wide (two-pane) layouts the Search button routes through focusSearch so a
// click drops focus into the box and selects any existing query, ready to
// overtype (also works when Search is already active). In single-pane mode we
// deliberately DON'T do this: auto-focusing there forces the on-screen keyboard
// open the moment you tap the tab, which is jarring — so it's a plain tab
// switch and the user taps the box themselves when they want to type.
$$("#tabbar .tab-btn").forEach(b => b.addEventListener("click", () => {
  const t = b.dataset.tab;
  if (t === "search" && isWide()) focusSearch();
  else switchTabSoon(t);
}));
$("#show-past").addEventListener("click", () => {
  state.showPast = !state.showPast;
  saveState();
  // Say what the button has just done.
  flashToast(state.showPast ? "Past items shown" : "Past items hidden");
  // Listing or dropping what is over changes the list height above the fold,
  // so re-pin on the nearest session/talk instead of letting the scroll drift.
  rerenderPreservingAnchor();
});
$("#date-range-toggle").addEventListener("click", showDateRangeSheet);

// Periodically save scroll position so reloads land in the same place.
// On narrow screens the window scrolls; on wide screens the left pane
// scrolls inside #content (so its scrollbar sits at the pane's right
// edge). Wire the same handler to both so the indicator updates and the
// position is saved regardless of which element is actually scrolling.
let _scrollSaveTimer = null;
function onLeftScroll() {
  updateStickyAll();
  winSchedule();
  clearTimeout(_scrollSaveTimer);
  _scrollSaveTimer = setTimeout(() => {
    snapshotScroll();
    // Keep the current history entry's snapshot scroll fresh too, so a later
    // Back/Forward that lands back here restores the user's actual position.
    _replaceNav();
    saveState();
  }, 350);
}
window.addEventListener("scroll", onLeftScroll, { passive: true });
$("#content").addEventListener("scroll", onLeftScroll, { passive: true });

// Types panel toggle
$("#types-toggle").addEventListener("click", () => toggleTypesPanel());
// Tap outside the types panel to close it
document.addEventListener("click", (e) => {
  if (!state.typesPanelOpen) return;
  if (e.target.closest("#types-panel") || e.target.closest("#types-toggle")) return;
  toggleTypesPanel(false);
}, true);

// Swallow swipe-back from edge if it would close us mid-stack (we still
// rely on the in-app back button; phones can use the visible Back).
// We do NOT push history entries — that gets confusing with per-tab stacks.

// Re-render when the viewport crosses the wide/narrow breakpoint so the
// Me pane appears/disappears and the left column re-flows. Also redraw
/* Pin the app-shell column to the ACTUALLY-visible viewport height.
   visualViewport.height excludes the browser's dynamic toolbar and updates as
   it shows/hides, so this fixes the Firefox-Android case where 100dvh resolves
   to a fixed (toolbar-hidden) height and leaves a gap below the tab bar until a
   scroll forces a recompute. Falls back to innerHeight where visualViewport is
   unavailable. We write a CSS var (--app-h) rather than body.style.height so
   the wide layout — which sets body height:auto — is unaffected; only the
   narrow app-shell consumes --app-h. rAF-coalesced because visualViewport can
   fire a burst of resize/scroll events during a toolbar animation. */
let _appHRaf = null;
function syncAppHeight() {
  if (_appHRaf) return;
  _appHRaf = requestAnimationFrame(() => {
    _appHRaf = null;
    const vv = window.visualViewport;
    // During a pinch-zoom the visual viewport legitimately shrinks (that IS
    // the zoom), and it also pans (offsetTop changes). Re-pinning --app-h to
    // that shrunken height mid-gesture fights the zoom and makes the layout
    // jump. So while zoomed (scale !== 1), leave --app-h alone and let the
    // user zoom/pan normally; we re-sync once they return to scale 1.
    if (vv && Math.abs(vv.scale - 1) > 0.01) return;
    // Use the SMALLER of the visual-viewport height and the layout-viewport
    // height (documentElement.clientHeight). These diverge during Firefox's
    // toolbar dance: e.g. visualViewport.height=898 while clientHeight=833.
    // The body is laid out in the LAYOUT viewport, so pinning it to the larger
    // visual height (898) makes the shell 65px taller than its 833 layout box —
    // it overflows below the visible fold into a band of empty space you can
    // pinch-pan to, with the bottom bar pushed down into it. Taking the min is
    // the largest height that fits within BOTH viewports, so the shell never
    // overflows regardless of which way the two diverge.
    const layoutH = document.documentElement.clientHeight || 0;
    const visualH = vv ? vv.height : window.innerHeight;
    let h = layoutH > 0 ? Math.min(visualH, layoutH) : visualH;
    // Round the cap UP. --app-h is used as body's max-height; visualViewport
    // reports fractional values (e.g. 832.9166px) and the body's true height
    // (from top:0;bottom:0) is the integer layout viewport (833). A fractional
    // cap of 832.92 would shave the 833 body to 832.92 and re-open the very
    // sub-pixel gap below the tab bar we're fixing. Ceiling ensures the cap is
    // >= the integer height in the steady state (so it never shrinks the body
    // there) while still clamping to ~visible height when the viewports truly
    // diverge.
    h = Math.ceil(h);
    if (h > 0) document.documentElement.style.setProperty("--app-h", h + "px");
  });
}
syncAppHeight();
if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", syncAppHeight);
  window.visualViewport.addEventListener("scroll", syncAppHeight);
}
window.addEventListener("resize", syncAppHeight);
window.addEventListener("orientationchange", syncAppHeight);
// Also re-pin on wake/visibility regain — a toolbar state change while hidden
// (e.g. returning from another tab/app) won't have fired a resize.
window.addEventListener("pageshow", syncAppHeight);

// the Me-pane connector tree on any width change while wide, since the
// SVG geometry depends on the pane's width. A debounce keeps drags cheap.
/* Whether the list's scrollbar takes room beside it (a styled or a classic
   scrollbar) or floats over it (most phones' own): see html.sb-room. */
function noteScrollbarRoom() {
  const root = document.documentElement;
  const takesRoom = (el) => !!el && el.offsetWidth - el.clientWidth > 1;
  const c = $("#content");
  root.classList.toggle("sb-room", takesRoom(c));
  root.classList.toggle("sb-room-me", takesRoom($("#me-content")));
  // How far the list's bubbles stand in from its right edge (read after the
  // classes above, which change the padding): see .icon-btn.over-plus.
  if (c) {
    const inset = c.offsetWidth - c.clientWidth + (parseFloat(getComputedStyle(c).paddingRight) || 0);
    root.style.setProperty("--list-inset-r", inset.toFixed(2) + "px");
  }
  // On the Sessions list, the + column's own distance from the bar's right
  // edge (--plus-edge-r), from a + that is on the page.
  const bar = $("#topbar");
  const plus = (c && bar && state.activeTab === "sessions" && currentTopView() === "list")
    ? c.querySelector(".bubble .schedule-btn") : null;
  if (plus) {
    const edge = bar.getBoundingClientRect().right - plus.getBoundingClientRect().right;
    if (edge > 0 && edge < 80) root.style.setProperty("--plus-edge-r", edge.toFixed(3) + "px");
  }
}

let _wasWide = isWide();
window.addEventListener("resize", () => {
  noteScrollbarRoom();
  const nowWide = isWide();
  if (nowWide !== _wasWide) {
    _wasWide = nowWide;
    applyMeWidth();                // re-clamp/apply pane width for new vw
    render();                      // full re-render across the breakpoint
  } else {
    // Width changed without crossing the breakpoint: re-evaluate the bits
    // whose fit depends on width — the "Filter:" label, the "My Schedule"/
    // "Me" titles, and the date/time indicator's date length.
    fitBottomControls();
    if (state.activeTab === "me" && currentTopView() === "list") {
      fitTitle($("#page-title"), "My Schedule", "Me");
    }
    fitTitle($(".me-pane-title"), "My Schedule", "Me");
    updateStickyAll();
  }
  // Width-dependent connector redraws are handled by the other (debounced)
  // resize listener above; nothing more to do here.
}, { passive: true });

noteScrollbarRoom();
applyMeWidth();
applyFontScale();   // restore the saved text-size multiplier before first paint
initMeResize();
initMePaneScroll();
render();
seedBackHistory();  // mirror any restored drill-in depth into browser history

/* Keep the visible list's time-derived state ("Now" marker, and items
   aging out as they end when Show past is OFF) accurate — WITHOUT a blind
   once-a-minute redraw.

   The program is fixed and fully known up front, so the list's time-derived
   state only changes at discrete instants: when an item STARTS (upcoming→now)
   or ENDS (now→past, and falls off the list when Show past is OFF). Both kinds
   of instant also move the "Now" marker. So instead of polling every 60 s
   (which redrew even when nothing had changed — and every redraw tears down
   and rebuilds the Me-pane connector SVG, so the connectors visibly flicker),
   we wake only AT those boundaries. Each wake-up coincides with a real state
   change, so a redraw there is warranted rather than gratuitous.

   The redraw body below is byte-for-byte the old interval's: same typing/focus
   guard, same "top-level list views only" gate, same full render(). Only the
   SCHEDULING changed (boundary timeouts instead of a fixed interval); the
   render mechanism is untouched. */

/* All distinct session/talk boundary instants (start and end), ms epoch,
   ascending. Computed once — the program never changes during a session.
   Mirrors the CONFERENCE_END_MS idiom above (same parse + isNaN guard). */
const TIME_BOUNDARIES_MS = (() => {
  const set = new Set();
  for (const x of [...DATA.sessions, ...DATA.talks]) {
    for (const v of [x.start_ts, x.end_ts]) {
      if (!v) continue;
      const t = new Date(v).getTime();
      if (!isNaN(t)) set.add(t);
    }
  }
  return [...set].sort((a, b) => a - b);
})();

// setTimeout delays are clamped by browsers to a signed 32-bit ms value
// (~24.8 days); a delay past that fires almost immediately. For a multi-day
// program the later boundaries exceed it, so we cap each scheduled delay and
// simply re-arm when the intermediate wake-up fires. Well under the 2^31-1 ms
// limit, with headroom.
const MAX_TIMEOUT_MS = 12 * 60 * 60 * 1000;   // 12 h

let _tickTimer = null;

function refreshTimeState() {
  // Don't re-render while the user is typing. render() rebuilds the list
  // DOM wholesale; if focus is in an input that lives inside the list view
  // (e.g. the Search box), the focused node gets destroyed and replaced,
  // dropping the caret mid-keystroke. Skip when an editable element is
  // focused — the next boundary (or the visibility re-arm) catches up.
  const ae = document.activeElement;
  if (ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" ||
             ae.isContentEditable)) return;

  const tab = state.activeTab;
  const stack = state.tabStacks[tab];
  const top = stack[stack.length - 1];
  if (top && top.view === "list") render();
}

/* Arm a single timeout for the next future boundary (capped at
   MAX_TIMEOUT_MS). On fire: redraw if a boundary has actually passed, then
   re-arm for the one after. Idempotent — safe to call repeatedly (e.g. from
   the visibility/focus re-arm); it always clears any pending timer first.

   NOTE: this schedules off the wall clock read at arm time. A system-clock
   jump while the page stays foregrounded (e.g. manual clock change, NTP step)
   isn't actively watched — we'd rather not reintroduce a poll for that rare
   case. The visibility/pageshow/focus re-arm below recomputes "now" and
   redraws on the common trigger for clock changes (travel: unlock the device
   after a timezone change), which covers it in practice. */
function scheduleNextTick() {
  clearTimeout(_tickTimer);
  _tickTimer = null;

  // The boundaries are on the conference's clock, so "now" must be too.
  const now = clockNowMs();
  const next = TIME_BOUNDARIES_MS.find(t => t > now);
  if (next == null) return;   // every boundary is past — nothing left to do

  const delay = Math.min(next - now, MAX_TIMEOUT_MS);
  _tickTimer = setTimeout(() => {
    // If this fire is a real boundary (not just a MAX_TIMEOUT_MS re-arm
    // wake-up), the time state changed — redraw. The find() above guarantees
    // `next` was the soonest boundary; if we've reached it, refresh.
    if (clockNowMs() >= next) refreshTimeState();
    scheduleNextTick();        // arm for the following boundary
  }, delay);
}

/* Coming back from background/sleep: a single queued timeout can't fire for
   each boundary the device slept through, so on wake we redraw (catching up
   whatever crossed while hidden) and re-arm from the current clock. Covers
   throttled/suspended timers and clock changes that land while we were away. */
function rearmOnWake() {
  if (document.visibilityState === "hidden") return;
  refreshTimeState();
  scheduleNextTick();
}
document.addEventListener("visibilitychange", rearmOnWake);
window.addEventListener("pageshow", rearmOnWake);
window.addEventListener("focus", rearmOnWake);

scheduleNextTick();

// The app is up: the page that stands in for it until then goes (.start-note).
window.__fcaUp = true;
{
  const note = document.getElementById("start-note");
  if (note) note.remove();
}
</script>
<!-- Embedded papers (the _papers build only): one inert element per paper,
     placed AFTER the app script so the page renders before the (large) PDF
     bytes are read. They are NOT executed (non-JS type) and never parsed as a
     giant JS literal — paperUrlFor() reads a single element's base64 on demand.
     Collapses to nothing in the normal build. -->
__PAPERS_BLOBS__
</body>
</html>
"""


def _strip_js_comments(s: str) -> str:
    """Remove // and /* */ comments from JS source while preserving comment
    markers that appear inside string literals, template literals, and regex
    literals. Char-by-char state machine: the only reliable way to tell a
    regex literal from division is to track whether the previous significant
    token expects a value, so we keep `prev` (last non-space char emitted).

    Conservative by construction: anything that isn't unambiguously a comment
    is emitted verbatim, so worst case we keep a comment, never delete code.
    """
    out = []
    i, n = 0, len(s)
    prev = ""   # last significant (non-space) char, for regex-vs-divide
    while i < n:
        c = s[i]
        nxt = s[i + 1] if i + 1 < n else ""
        # string / template literals — copy through untouched
        if c in "\"'`":
            q = c
            out.append(c)
            i += 1
            while i < n:
                out.append(s[i])
                if s[i] == "\\":            # escape: copy next char too
                    if i + 1 < n:
                        out.append(s[i + 1])
                    i += 2
                    continue
                if s[i] == q:
                    i += 1
                    break
                i += 1
            prev = q
            continue
        # line comment — drop to end of line (keep the newline)
        if c == "/" and nxt == "/":
            j = s.find("\n", i)
            if j == -1:
                j = n
            i = j
            continue
        # block comment. A /*! ... */ comment is a PRESERVED license/legal
        # comment (the convention real minifiers honor) — copy it through
        # verbatim. Any other /* ... */ is dropped through its closing */.
        if c == "/" and nxt == "*":
            j = s.find("*/", i + 2)
            end = n if j == -1 else j + 2
            if i + 2 < n and s[i + 2] == "!":      # /*! preserved banner
                out.append(s[i:end])
                prev = "/"
            i = end
            continue
        # regex literal — a '/' where a value is expected. Copy through to its
        # closing '/', honoring char classes ([...] may contain an unescaped /)
        if c == "/" and prev in "(,=:[!&|?{};":
            out.append(c)
            i += 1
            in_class = False
            while i < n:
                out.append(s[i])
                if s[i] == "\\":
                    if i + 1 < n:
                        out.append(s[i + 1])
                    i += 2
                    continue
                if s[i] == "[":
                    in_class = True
                elif s[i] == "]":
                    in_class = False
                elif s[i] == "/" and not in_class:
                    i += 1
                    break
                i += 1
            prev = "/"
            continue
        out.append(c)
        if not c.isspace():
            prev = c
        i += 1
    return "".join(out)


def _strip_block_comments(s: str) -> str:
    """Remove /* */ comments from CSS, preserving /*! ... */ license banners
    (same convention as the JS pass). CSS has no string/regex ambiguity that
    matters for this template, so a non-greedy removal that skips bang-comments
    is safe."""
    return re.sub(r"/\*(?!!).*?\*/", "", s, flags=re.S)


def minify_html(template: str) -> str:
    """Strip comments from the TEMPLATE (pre-data-splice). Operates on the
    three regions by their delimiters: the <script> body (JS), the <style>
    body (CSS), and HTML <!-- --> comments in the markup. Collapses the blank
    lines that stripping leaves behind, but does NOT collapse whitespace inside
    the JS/CSS beyond that — keeping line structure makes the rare production
    debug far less painful for a near-identical size win once gzipped."""

    # JS: operate only inside <script>...</script>.
    def _js(m: "re.Match[str]") -> str:
        return m.group(1) + _strip_js_comments(m.group(2)) + m.group(3)
    template = re.sub(r"(<script[^>]*>)(.*?)(</script>)", _js, template,
                      flags=re.S)

    # CSS: operate only inside <style>...</style>.
    def _css(m: "re.Match[str]") -> str:
        return m.group(1) + _strip_block_comments(m.group(2)) + m.group(3)
    template = re.sub(r"(<style[^>]*>)(.*?)(</style>)", _css, template,
                      flags=re.S)

    # HTML comments in the markup. Guard against accidentally matching the JS
    # hack-comment idiom: there are none here, and <script>/<style> bodies were
    # already processed above, so a plain removal across the whole doc is fine
    # for the remaining markup-level <!-- --> only. To avoid touching anything
    # inside the (already comment-stripped) script/style, we only remove HTML
    # comments that aren't within those — but since JS/CSS comments are gone,
    # any surviving <!-- --> is genuine markup. Safe to remove globally.
    template = re.sub(r"<!--(?!!).*?-->", "", template, flags=re.S)

    # Collapse runs of blank lines left by stripping.
    template = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", template)
    return template


def _ensure_minifier():
    """Import and return the `minify` module (the tdewolff-minify package),
    installing it on the fly if it isn't already available, as _ensure_pypdf
    does for its own. Only a ready-built file is accepted: the package's
    source needs a compiler toolchain, and a failed compile is slower and
    louder than doing without. Returns None when the module can't be had;
    the caller then leaves the code as it is."""
    import importlib
    try:
        mod = importlib.import_module("minify")
    except ImportError:
        mod = None
    except Exception as e:                                # noqa: BLE001
        print(f"[minify] the code minifier would not load ({e}); "
              "building without that step (a slightly larger app).")
        return None
    if mod is None:
        print("[minify] tdewolff-minify not installed - installing it now "
              "(shrinks the app's script and styles) ...")
        try:
            subprocess.check_call(
                [sys.executable, "-m", "pip", "install", "--quiet",
                 "--only-binary=:all:", "tdewolff-minify"])
            importlib.invalidate_caches()
            mod = importlib.import_module("minify")
        except Exception as e:                            # noqa: BLE001
            print(f"[minify] could not install tdewolff-minify ({e}); "
                  "building without that step (a slightly larger app).")
            return None
    if not (callable(getattr(mod, "string", None))
            and callable(getattr(mod, "config", None))):
        print("[minify] another module named `minify` is installed, not "
              "tdewolff-minify; building without that step.")
        return None
    return mod


def minify_code(template: str) -> str:
    """Minify the body of every <script> and <style> block of the TEMPLATE
    (pre-data-splice): whitespace, syntax, and the names of local variables
    and parameters. The markup between the blocks is left alone. Returns the
    template unchanged when the minifier can't be had (see _ensure_minifier).

    A block is kept as it was if the minifier fails on it, if a closing tag
    turned up inside its result, or if a placeholder token (__DATA_INIT__)
    was lost or repeated: each would break the page or the splices that
    follow, and an unminified block is only larger."""
    minifier = _ensure_minifier()
    if minifier is None:
        return template
    try:
        minifier.config({"js-keep-var-names": False,
                         "js-version": MINIFY_JS_VERSION})
    except Exception as e:                                # noqa: BLE001
        print(f"[minify] the code minifier refused its settings ({e}); "
              "building without that step.")
        return template
    opening = re.compile(r"<(script|style)>")
    token = re.compile(r"__[A-Z][A-Z_]*__")
    out, pos = [], 0
    while True:
        # Each block is skipped whole once handled, so a "<style>" inside the
        # script's own strings is never taken for a block.
        m = opening.search(template, pos)
        if not m:
            break
        kind = m.group(1)
        end = template.find(f"</{kind}>", m.end())
        if end == -1:
            break
        body = template[m.end():end]
        try:
            new = minifier.string(
                "application/javascript" if kind == "script" else "text/css",
                body)
        except Exception as e:                            # noqa: BLE001
            print(f"[minify] a <{kind}> block could not be minified ({e}); "
                  "left as it was.")
            new = body
        if (f"</{kind}" in new.lower()
                or sorted(token.findall(new)) != sorted(token.findall(body))):
            print(f"[minify] a minified <{kind}> block failed its checks; "
                  "left as it was.")
            new = body
        out.append(template[pos:m.end()])
        out.append(new)
        pos = end
    out.append(template[pos:])
    return "".join(out)


def _ensure_pypdf():
    """Import and return the `pypdf` module, installing it on the fly if
    it isn't already available. Paper embedding (the _papers build) slices
    page ranges out of source PDFs, which needs pypdf; rather than make
    that a hard prerequisite, we pip-install it the first time it's
    needed. Returns None if the import still fails after attempting an
    install (the caller then skips embedding rather than crashing)."""
    try:
        import pypdf
        return pypdf
    except ImportError:
        pass
    print("[papers] pypdf not installed — installing it now "
          "(needed to slice paper page ranges) …")
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--quiet", "pypdf"])
    except Exception as e:                                # noqa: BLE001
        print(f"[papers] could not install pypdf ({e}); "
              "skipping paper embedding.")
        return None
    try:
        import pypdf
        return pypdf
    except ImportError as e:
        print(f"[papers] pypdf still unimportable after install ({e}); "
              "skipping paper embedding.")
        return None


def _slice_pdf_pages(pypdf, reader, first_1based: int,
                     last_1based: int) -> bytes:
    """Return the bytes of a new PDF containing pages
    [first_1based, last_1based] (inclusive, 1-based) of `reader`. Page
    numbers are clamped to the document's real range."""
    import io as _io

    n = len(reader.pages)
    first = max(1, int(first_1based))
    last = min(n, int(last_1based))
    writer = pypdf.PdfWriter()
    for p in range(first - 1, last):            # to 0-based half-open
        writer.add_page(reader.pages[p])
    buf = _io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_papers_blobs(data: dict) -> str:
    """Return the HTML for the embedded papers — ONE inert element per paper —
    by slicing each talk's recorded page range out of its source PDF. Used only
    in the _papers build; returns an empty string when there is nothing to embed.

    Each talk's `paper` is an object
        {"file": "<name>", "pages": [first, last]}   # 1-based, inclusive
    where `file` is relative to the conference's data/ directory. The builder
    opens each distinct source PDF once (caching the reader), slices the page
    range, and emits an element

        <script type="text/fca-paper" id="fca-paper-<talk_id>"
                data-mime="application/pdf">BASE64</script>

    keyed by the talk's id. The `text/fca-paper` type is non-executable, so the
    browser stores each element's base64 as inert text WITHOUT the JS engine
    parsing it — that is what lets the page render before the (potentially huge)
    paper bytes are read; paperUrlFor() decodes a single element on demand. These
    elements are placed at the very end of <body> (after the app script). Talks
    with no `paper`, an unreadable source, or a bad page range are skipped (the
    doc-icon button is gated on per-talk presence in the JS, so a skip just means
    no button)."""
    if PAPERS_DATA_DIR is None:
        print("[papers] PAPERS_MODE is set but FCA_PAPERS_DATA_DIR is not — "
              "skipping paper embedding.")
        return ""
    if not PAPERS_DATA_DIR.is_dir():
        print(f"[papers] data dir {PAPERS_DATA_DIR} does not exist — "
              "skipping paper embedding.")
        return ""
    # Only pay the pypdf import/install cost if at least one talk actually
    # carries a paper reference.
    if not any(isinstance(t.get("paper"), dict) for t in data.get("talks") or []):
        return ""
    pypdf = _ensure_pypdf()
    if pypdf is None:
        return ""

    # Cache one PdfReader per distinct source file (the whole book is read
    # once, not once per talk).
    readers: dict[str, object] = {}

    def _reader_for(name: str):
        if name in readers:
            return readers[name]
        src = PAPERS_DATA_DIR / name
        if not src.is_file():
            print(f"[papers]   source PDF not found: {src}")
            readers[name] = None
            return None
        try:
            readers[name] = pypdf.PdfReader(str(src))
        except Exception as e:                            # noqa: BLE001
            print(f"[papers]   could not open {src} ({e})")
            readers[name] = None
        return readers[name]

    entries: dict[str, dict[str, str]] = {}
    total_raw = 0
    for t in data.get("talks") or []:
        ref = t.get("paper")
        tid = t.get("id")
        if not isinstance(ref, dict) or not tid:
            continue
        name = ref.get("file")
        pages = ref.get("pages")
        if not name or not isinstance(pages, (list, tuple)) or len(pages) != 2:
            print(f"[papers]   talk {tid}: malformed paper ref {ref!r}; "
                  "skipping.")
            continue
        reader = _reader_for(name)
        if reader is None:
            continue
        try:
            raw = _slice_pdf_pages(pypdf, reader, pages[0], pages[1])
        except Exception as e:                            # noqa: BLE001
            print(f"[papers]   talk {tid}: could not slice "
                  f"{name} pages {pages} ({e}); skipping.")
            continue
        entries[tid] = {
            "mime": "application/pdf",
            "b64": base64.b64encode(raw).decode("ascii"),
        }
        total_raw += len(raw)
    if not entries:
        print("[papers] no papers resolved — embedding nothing.")
        return ""
    # One inert element per paper. base64 is [A-Za-z0-9+/=] only, so it can never
    # contain "</script>" — no escaping needed, and nothing here is executed.
    parts = [
        f'<script type="text/fca-paper" id="fca-paper-{tid}" '
        f'data-mime="{e["mime"]}">{e["b64"]}</script>'
        for tid, e in entries.items()
    ]
    html = "\n".join(parts)
    print(f"[papers] embedded {len(entries):,} paper(s), "
          f"{total_raw / (1024 * 1024):.1f} MB raw "
          f"-> {len(html) / (1024 * 1024):.1f} MB of inert base64 elements.")
    return html


# =============================================================================
# Display-code synthesis + id assignment (build time)
#
# The app shows a human-facing "conference code" for each session/talk (e.g.
# "AM1C", "AM1C.3") but uses an opaque internal `id` purely as a key. The
# processor emits only the first, per item:
#   * code — the REAL conference-assigned code, or "" when the conference
#            assigns none (so one is SYNTHESIZED here).
# It emits no ids at all: a talk is simply listed under its session. This pass
# resolves each item's DISPLAY code into `code` (synthesizing where asked), then
# assigns the ids the app keys on and writes the talk_ids/session_id links in
# them — so the persistence/lookup key is fully decoupled from the (possibly
# synthesized, drift-prone) display code. The synth heuristic is the one that
# used to live in the cleo processor; centralizing it here means every
# conference shares one implementation.
#
# The app's ids are what a saved schedule, a note and a sync code refer to, so
# they have to survive a program update. item_ids.py sees to that: it remembers
# each conference's ids from one build to the next (in IDS_FILE) and hands every
# id on to the item it now belongs to, however that item has changed.
# =============================================================================
_CODE_SLUG_STOPWORDS = {"the", "of", "and", "a", "an", "in", "on", "for",
                        "to", "with", "at"}

# A standalone Roman numeral (I, II, …, IV, IX, XII, …). Used to keep a trailing
# session-number whole in the acronym: "Summer Session IV" -> "SSIV".
_CODE_ROMAN_RE = re.compile(
    r"(?=[MDCLXVI])M{0,3}(?:C[MD]|D?C{0,3})(?:X[CL]|L?X{0,3})(?:I[XV]|V?I{0,3})",
    re.I)

# Titles that are really a break, not a talk (the program sometimes lists these
# as talks). Skipped when NUMBERING synthesized talk codes so they don't consume
# a "<session>.<n>" slot. One optional qualifier + "break".
_BREAK_RE = re.compile(
    r"(?:coffee|tea|lunch|morning|afternoon|evening|networking|refreshment|refreshments)?"
    r"\s*break", re.I)


def _is_roman(word: str) -> bool:
    return bool(word) and _CODE_ROMAN_RE.fullmatch(word) is not None


def _is_break_title(title: str) -> bool:
    return bool(_BREAK_RE.fullmatch((title or "").strip()))


def _slugify_for_code(title: str) -> str:
    """Acronym from a title: the first letter of each significant word (filler
    words like "of"/"the" dropped). A trailing session NUMBER — a Roman numeral
    ("Summer Session IV" -> "SSIV") or a short Arabic number ("Poster Session 2"
    -> "PS2") — is kept WHOLE so sibling sessions stay distinct; long digit runs
    (e.g. a year) are treated as ordinary words. A lone significant word
    contributes its first few letters ("Microscopy" -> "MICR") so it isn't a
    single initial — UNLESS a number follows, which already disambiguates
    ("Workshop I" -> "WI", not "WORKI"). "" when there are no usable words
    (caller falls back to EVENTn)."""
    words = re.findall(r"[A-Za-z0-9]+", title or "")
    if not words:
        return ""
    last = words[-1]
    if _is_roman(last):
        trailing = last.upper()
    elif re.fullmatch(r"\d{1,2}", last):     # 1–99: a session number, not a year
        trailing = last
    else:
        trailing = None
    body = words[:-1] if trailing else words
    sig = [w for w in body
           if len(w) > 1 and w.lower() not in _CODE_SLUG_STOPWORDS]
    if len(sig) >= 2:
        acr = "".join(w[0].upper() for w in sig)
    elif len(sig) == 1:
        # Lone word: expand to its first letters so it isn't a single initial,
        # but a trailing number already disambiguates, so just take the initial
        # there ("Workshop I" -> "WI", "Workshop 1" -> "W1").
        acr = sig[0][0].upper() if trailing else sig[0][:4].upper()
    else:
        acr = ""
    return acr + (trailing or "")


def _resolve_display_codes_and_ids(data: dict) -> None:
    """Resolve every session/talk's display `code` (synthesizing where the
    conference assigns none), then give each item the id the app keys on and
    write the links between them (`session_id`, `talk_ids`). Mutates `data` in
    place. See section header above."""
    sessions = data.get("sessions") or []
    talks = data.get("talks") or []
    # Position, in `sessions`, of each talk's session (see _flatten_program).
    session_place = [s.pop("_mark") for s in sessions]
    at = {mark: i for i, mark in enumerate(session_place)}
    parent = [at[t.pop("_session")] for t in talks]

    def _disp_and_flag(item):
        # (display, needs_synth): the program's own code, or "" => synthesize.
        c = (item.get("code") or "").strip()
        return c, (c == "")

    n_synth_sessions = 0
    n_synth_talks = 0

    # ---- 1. Sessions: resolve, then synthesize the code-less ones ----------
    for s in sessions:
        s["_disp"], s["_needs"] = _disp_and_flag(s)

    # Seed the dedup set with the REAL codes too, so a synthesized code can
    # never collide with — and visually masquerade as — a real one.
    used = {s["_disp"] for s in sessions if not s["_needs"] and s["_disp"]}
    other = 0
    # In start-time order; sessions starting together keep their program order.
    for s in sorted((x for x in sessions if x["_needs"]),
                    key=lambda x: x.get("start_ts") or ""):
        slug = _slugify_for_code(s.get("title") or "")
        if slug:
            code = slug
            if code in used:
                k = 2
                while f"{slug}{k}" in used:
                    k += 1
                code = f"{slug}{k}"
        else:
            other += 1
            code = f"EVENT{other}"
            while code in used:
                other += 1
                code = f"EVENT{other}"
        used.add(code)
        s["_disp"] = code
        n_synth_sessions += 1

    # ---- 2. Talks: resolve, then synthesize code-less ones as "<sess>.<n>" -
    for t in talks:
        t["_disp"], t["_needs"] = _disp_and_flag(t)
    # Group by session and number by chronological position WITHIN the session
    # (so a talk that's 3rd in its session reads "<sesscode>.3"), assigning only
    # to the ones that need it; real-coded talks keep their own code. Breaks
    # ("Coffee Break"/"Break") are sometimes listed as talks — they don't consume
    # a number slot, so the real talks around them stay correctly numbered; a
    # break that still needs a code gets a small title acronym instead.
    # Each session's talks (as positions in `talks`), in the order the program
    # lists them — which need not be by start time: an untimed item can sit
    # anywhere in a session.
    place = [t.pop("_place") for t in talks]
    members: list = [[] for _ in sessions]
    for i in sorted(range(len(talks)), key=place.__getitem__):
        members[parent[i]].append(i)
    for s, group in zip(sessions, members):
        base = s["_disp"] or "?"
        n = 0
        # Talks starting together keep their program order.
        for t in sorted((talks[i] for i in group),
                        key=lambda t: t.get("start_ts") or ""):
            if _is_break_title(t.get("title")):
                if t["_needs"]:
                    t["_disp"] = _slugify_for_code(t.get("title") or "") or "BREAK"
                    n_synth_talks += 1
                continue                       # breaks don't take a number slot
            n += 1
            if t["_needs"]:
                t["_disp"] = f"{base}.{n}"
                n_synth_talks += 1

    # ---- 3. Assign the app's ids; write the links between items ------------
    session_ids, talk_ids, id_notes = item_ids.assign(
        sessions, talks, parent, session_place, place, IDS_FILE)

    for s, new_id, group in zip(sessions, session_ids, members):
        s["id"] = new_id
        s["talk_ids"] = [talk_ids[i] for i in group]
        s["code"] = s.pop("_disp")
        s.pop("_needs")
    for t, new_id, p in zip(talks, talk_ids, parent):
        t["id"] = new_id
        t["session_id"] = session_ids[p]
        t["code"] = t.pop("_disp")
        t.pop("_needs")

    print(f"[codes] synthesized {n_synth_sessions} session + {n_synth_talks} "
          f"talk code(s).")
    for note in id_notes:
        print(f"[ids]   {note}")


# -----------------------------------------------------------------------------
# Venue maps (optional). The curator maps the venue's floors, and the
# processor passes the mapping through as "maps" in conference_data.json (see
# "Venue maps" in scripts/docs/CONFERENCE_JSON.md, and
# scripts/docs/VENUE_MAPS.md for how a floor is mapped). This pass works out
# the outlines of a floor that names a floor plan instead of carrying them
# (venue_map_vector.py reads them from the plan in data/), validates the
# mapping, links each mapped room to the program's location strings, drops
# rooms the program never uses, and leaves the result in data["maps"] for the
# app's Map view. Nothing here is conference-specific.
# -----------------------------------------------------------------------------
_MAP_KINDS = ("hall", "room", "restroom", "stairs", "elevator", "escalator",
              "entrance")
# Words that carry no identity in a room name ("the Aspen room" is "Aspen").
_MAP_FILLER_WORDS = frozenset({"the", "room", "rm"})
# Tokens that join several rooms in one location string ("A and B", "1+2").
_MAP_JOINERS = frozenset({"and", "&", "+", ",", "/", "-", "–", "to"})
_MAP_RANGE_JOINERS = frozenset({"-", "–", "to"})

# How long the head of an arrow along a staircase is, in widths of the arrow
# (MAP_ARROW in the app draws it).
_MAP_ARROW_HEAD = 0.5


def _map_words(s, keep_joiners: bool = False) -> list:
    """Fold a room/location string to comparable words: accents and case
    dropped, parenthesised asides removed, filler words removed. Joining
    tokens are kept only on request (the combined-room rule reads them)."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    s = re.sub(r"\([^)]*\)", " ", s)
    out = []
    for tok in re.findall(r"[a-z0-9]+|[&+,/\-–]", s):
        if tok in _MAP_FILLER_WORDS:
            continue
        if not keep_joiners and tok in _MAP_JOINERS:
            continue
        out.append(tok)
    return out


def _map_natural_key(tok: str):
    return (0, int(tok), "") if tok.isdigit() else (1, 0, tok)


def _map_match_combined(words: list, groups: dict) -> list:
    """Rooms named by a shared stem plus a list of endings: "<stem> 1+2",
    "<stem>s B & C", "<stem> 1-3", "<stem> ABC", or the bare stem for all of
    them. `groups`
    maps a stem (tuple of words) to {ending: [room keys]}. The ending list must
    run to the end of the location, so "<stem> 1 Foyer" matches nothing."""
    for stem in sorted(groups, key=len, reverse=True):
        endings = groups[stem]
        n = len(stem)
        for i in range(len(words) - n + 1):
            run = words[i:i + n]
            if any(w in _MAP_JOINERS for w in run):
                continue
            last = run[-1]
            if run[:-1] != list(stem[:-1]) or last not in (
                    stem[-1], stem[-1] + "s", stem[-1] + "es"):
                continue
            order = sorted(endings, key=_map_natural_key)
            # Letter endings written together ("<stem> ABC" for sections A, B
            # and C) read as a list, provided every letter is an ending.
            tail = []
            for tok in words[i + n:]:
                if (tok not in endings and len(tok) > 1 and tok.isalpha()
                        and all(ch in endings for ch in tok)):
                    tail.extend(tok)
                else:
                    tail.append(tok)
            picked, prev, ranging, ok = [], None, False, True
            for tok in tail:
                if tok in _MAP_JOINERS:
                    ranging = tok in _MAP_RANGE_JOINERS and prev is not None
                    continue
                if tok not in endings:
                    ok = False
                    break
                if ranging and prev in endings:
                    a, b = order.index(prev), order.index(tok)
                    picked.extend(order[a + 1:b])
                picked.append(tok)
                prev, ranging = tok, False
            if not ok:
                continue
            if not picked:
                picked = order          # the bare stem: every room that shares it
            keys = []
            for e in picked:
                for k in endings[e]:
                    if k not in keys:
                        keys.append(k)
            return keys
    return []


def _map_match_locations(rooms: list, locations: list) -> dict:
    """Link program location strings to mapped rooms. `rooms` is a list of
    (key, name, explicit location strings). Returns {location: [keys]}.

    Tried in order, first hit wins:
      1. the location IS the room's name (or one of its explicit strings);
      2. the location names several rooms that share a stem (see above);
      3. the location ENDS with the room's name, after a building or floor
         qualifier ("<Building>, <Room>"); the longest such name wins."""
    names = {k: tuple(_map_words(n)) for k, n, _ in rooms}
    explicit = {k: {tuple(_map_words(x)) for x in (ex or [])}
                for k, _, ex in rooms}
    groups: dict = {}
    for k, w in names.items():
        if len(w) >= 2:
            groups.setdefault(w[:-1], {}).setdefault(w[-1], []).append(k)
    out = {}
    for loc in locations:
        w = tuple(_map_words(loc))
        if not w:
            continue
        hit = [k for k in names
               if (names[k] and names[k] == w) or w in explicit[k]]
        if not hit:
            hit = _map_match_combined(_map_words(loc, keep_joiners=True), groups)
        if not hit:
            tails = [k for k in names
                     if names[k] and len(names[k]) < len(w)
                     and w[-len(names[k]):] == names[k]]
            if tails:
                longest = max(len(names[k]) for k in tails)
                hit = [k for k in tails if len(names[k]) == longest]
        if hit:
            out[loc] = hit
    return out


def _map_ring(raw):
    """A polygon ring as [[x, y], ...] rounded to 0.1, or None if unusable."""
    if not isinstance(raw, list):
        return None
    ring = []
    for p in raw:
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            return None
        pt = [round(x, 1), round(y, 1)]
        if not ring or ring[-1] != pt:
            ring.append(pt)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    return ring if len(ring) >= 3 else None


def _map_point_in(x: float, y: float, rings: list) -> bool:
    """Even-odd test against an outline and its holes."""
    inside = False
    for ring in rings:
        n = len(ring)
        for i in range(n):
            (ax, ay), (bx, by) = ring[i], ring[(i + 1) % n]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
    return inside


def _map_edge_dist(x: float, y: float, rings: list) -> float:
    best = float("inf")
    for ring in rings:
        n = len(ring)
        for i in range(n):
            (ax, ay), (bx, by) = ring[i], ring[(i + 1) % n]
            dx, dy = bx - ax, by - ay
            L = dx * dx + dy * dy
            t = 0.0 if L == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L))
            d = ((x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2) ** 0.5
            if d < best:
                best = d
    return best


def _map_centre(points: list, holes: list):
    """The centre of area of a polygon with holes (the mean of its corners
    if it has no area)."""
    area = sx = sy = 0.0
    for sign, ring in [(1, points)] + [(-1, h) for h in holes or []]:
        a = cx = cy = 0.0
        for k, (x0, y0) in enumerate(ring):
            x1, y1 = ring[(k + 1) % len(ring)]
            w = x0 * y1 - x1 * y0
            a += w
            cx += (x0 + x1) * w
            cy += (y0 + y1) * w
        if a:
            area += sign * abs(a) / 2
            sx += sign * abs(a) / 2 * cx / (3 * a)
            sy += sign * abs(a) / 2 * cy / (3 * a)
    if area <= 0:
        return (sum(p[0] for p in points) / len(points),
                sum(p[1] for p in points) / len(points))
    return sx / area, sy / area


def _map_label_spot(points: list, holes: list):
    """Where a label or icon sits in a polygon: its centre, so that the label
    is centred on the room. Where the centre is outside the shape or hard
    against a wall (an L-shaped room, a hallway), a point well inside it
    instead, the nearest such to the centre. Also returns the clearance
    around the spot and how far the shape runs to either side of it on the
    level line through it; the app uses those two to decide whether a label
    fits at the current zoom."""
    rings = [points] + list(holes or [])
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    mx, my = _map_centre(points, holes)
    step = (max(x1 - x0, y1 - y0) or 1.0) / 30
    cands = []
    nx, ny = max(2, int((x1 - x0) / step) + 1), max(2, int((y1 - y0) / step) + 1)
    for i in range(nx + 1):
        for j in range(ny + 1):
            x, y = x0 + (x1 - x0) * i / nx, y0 + (y1 - y0) * j / ny
            if _map_point_in(x, y, rings):
                cands.append((x, y, _map_edge_dist(x, y, rings)))
    if not cands:
        return [round(mx, 1), round(my, 1)], 0.0, 0.0
    far = max(c[2] for c in cands)
    centred = (_map_point_in(mx, my, rings)
               and _map_edge_dist(mx, my, rings) >= 0.5 * far)
    if centred:
        x, y, r = mx, my, _map_edge_dist(mx, my, rings)
    else:
        x, y, r = min((c for c in cands if c[2] >= 0.85 * far),
                      key=lambda c: (c[0] - mx) ** 2 + (c[1] - my) ** 2)
    cuts = []
    for ring in rings:
        n = len(ring)
        for k in range(n):
            (ax, ay), (bx, by) = ring[k], ring[(k + 1) % n]
            if (ay > y) != (by > y):
                cuts.append(ax + (y - ay) * (bx - ax) / (by - ay))
    left = max([c for c in cuts if c <= x], default=x)
    right = min([c for c in cuts if c >= x], default=x)
    if centred:
        return ([round(x, 1), round(y, 1)], round(r, 1),
                round(min(x - left, right - x), 1))
    x = (left + right) / 2                    # centre the label on that line
    r = min(r, _map_edge_dist(x, y, rings)) if _map_point_in(x, y, rings) else r
    return [round(x, 1), round(y, 1)], round(r, 1), round((right - left) / 2, 1)


def _map_align_points(raw) -> dict:
    """A floor's "align" entry as {name: (x, y)}, without what is unusable."""
    out = {}
    for name, at in (raw.items() if isinstance(raw, dict) else ()):
        if isinstance(at, (list, tuple)) and len(at) == 2:
            try:
                out[str(name)] = (float(at[0]), float(at[1]))
            except (TypeError, ValueError):
                pass
    return out


def _map_short_names(raw) -> list:
    """The shorter forms of a building's or a floor's name, as the curator
    lists them from the longest down: a list of names, or a single one."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [s for s in (x.strip() for x in raw if isinstance(x, str)) if s]


def _map_ways(raw) -> list:
    """Where a staircase or an escalator leads, as the curator gives it under
    "to": {floor: [x, y]}, each floor with a point past the end of the run a
    person walks towards to get there. Returned as [[floor, [x, y]], ...],
    without what is unusable. A run has two ends, so two floors at most."""
    out = []
    for name, at in (raw.items() if isinstance(raw, dict) else ()):
        name = " ".join(str(name).split())
        if name and isinstance(at, (list, tuple)) and len(at) == 2:
            try:
                out.append([name, [float(at[0]), float(at[1])]])
            except (TypeError, ValueError):
                pass
    return out[:2]


def _map_floor_named(floors: list, fi: int, name: str):
    """The place in `floors` of the floor that floor `fi` calls `name`: one of
    its own building's floors by its name, or any floor by its name or its
    "<building> · <floor>". None unless exactly one other floor answers."""
    def norm(text):
        return " ".join(str(text).split()).casefold()

    f = floors[fi]
    hits = [i for i, g in enumerate(floors) if i != fi
            and g["building"] == f["building"]
            and norm(g["floor"]) == norm(name)]
    if not hits:
        hits = [i for i, g in enumerate(floors) if i != fi
                and norm(name) in (norm(g["floor"]),
                                   norm(f"{g['building']} · {g['floor']}"))]
    return hits[0] if len(hits) == 1 else None


def _map_run_frame(pts: list) -> tuple:
    """The frame the app draws a staircase's steps in (mapStepFrame there):
    along its longest side. Returns (tx, ty, a0, a1, c0, c1): the direction of
    the run, and the outline's extent along it and across it."""
    best, tx, ty = -1.0, 1.0, 0.0
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        dx, dy = q[0] - p[0], q[1] - p[1]
        size = math.hypot(dx, dy)
        if size > best and size > 0:
            best, tx, ty = size, dx / size, dy / size
    along = [p[0] * tx + p[1] * ty for p in pts]
    across = [p[1] * tx - p[0] * ty for p in pts]
    return tx, ty, min(along), max(along), min(across), max(across)


def _map_arrows(floors: list) -> int:
    """Turn the "to" of each staircase and escalator into the floor's
    "arrows": one for each run and floor it leads to, down the middle of the
    run and pointing the way a person walks to get to that floor.

    An arrow is {"to": the floor's place in the list, "p": where its line
    starts, "q": where the line ends and the head begins (the end of the
    run), "w": the width its line and head are sized by}. Runs that lie side
    by side and lead the same way to the same floor (the two escalators of a
    pair, say) share one arrow between them. A run that leads to a floor
    which is not on the map gets none. Where two runs meet end to end and
    their heads would run into each other, each head is drawn at the end of
    its own run instead of past it. Each floor's box grows to hold the heads.
    Returns how many arrows there are."""
    count = 0
    for fi, f in enumerate(floors):
        runs = []
        for ai, a in enumerate(f["areas"]):
            for name, at in a.pop("to", None) or []:
                to = _map_floor_named(floors, fi, name)
                if to is None or "points" not in a:
                    print(f"[map] note: {a['kind']} on {f['floor']!r} leads to "
                          f"{name!r}, which is not a floor on the map; no arrow")
                    continue
                tx, ty, a0, a1, c0, c1 = _map_run_frame(a["points"])
                if at[0] * tx + at[1] * ty < (a0 + a1) / 2:
                    # The other end: turn the frame round, so that the arrow
                    # always runs towards a1.
                    tx, ty, a0, a1, c0, c1 = -tx, -ty, -a1, -a0, -c1, -c0
                if any(r["ai"] == ai and r["t"] == (tx, ty) for r in runs):
                    continue        # that end already leads somewhere
                runs.append({"ai": ai, "to": to, "t": (tx, ty),
                             "a": (a0, a1), "c": (c0, c1)})

        def span(run, frame):
            tx, ty = frame["t"]
            pts = f["areas"][run["ai"]]["points"]
            along = [p[0] * tx + p[1] * ty for p in pts]
            across = [p[1] * tx - p[0] * ty for p in pts]
            return min(along), max(along), min(across), max(across)

        def beside(r, o):
            if r["to"] != o["to"] or r["ai"] == o["ai"]:
                return False
            if r["t"][0] * o["t"][0] + r["t"][1] * o["t"][1] < 0.98:
                return False
            b0, b1, d0, d1 = span(o, r)
            (a0, a1), (c0, c1) = r["a"], r["c"]
            shared = min(a1, b1) - max(a0, b0)
            gap = max(d0 - c1, c0 - d1)
            return (shared >= 0.7 * min(a1 - a0, b1 - b0)
                    and gap <= 1.5 * min(c1 - c0, d1 - d0))

        groups = []
        for r in runs:
            joined = [g for g in groups if any(beside(r, o) for o in g)]
            for g in joined[1:]:
                joined[0].extend(g)
                groups.remove(g)
            (joined[0] if joined else groups.append([]) or groups[-1]).append(r)
        arrows = []
        for g in groups:
            head = g[0]
            tx, ty = head["t"]
            spans = [span(r, head) for r in g]
            a0, a1 = min(x[0] for x in spans), max(x[1] for x in spans)
            c0, c1 = min(x[2] for x in spans), max(x[3] for x in spans)
            mid, size = (c0 + c1) / 2, a1 - a0
            # A run that leads somewhere from its other end as well has a
            # head there too, and the two lines are one.
            mine = {r["ai"] for r in g}
            both = any(o is not g and {r["ai"] for r in o} == mine for o in groups)

            def spot(along, across=mid):
                return [round(along * tx - across * ty, 1),
                        round(along * ty + across * tx, 1)]

            w = min(c1 - c0, 0.6 * size)
            arrows.append({"to": head["to"], "w": round(w, 1),
                           "p": spot(a0 + (0 if both else 0.1 * size)),
                           "q": spot(a1), "u": (tx, ty)})

        def tip(a, back=0.0):
            reach = (1 - back) * _MAP_ARROW_HEAD * a["w"]
            return [round(a["q"][0] + a["u"][0] * reach, 1),
                    round(a["q"][1] + a["u"][1] * reach, 1)]

        def meet(a, b):
            steps = [i / 8 for i in range(9)]
            (ax, ay), (bx, by) = a["q"], b["q"]
            (cx, cy), (dx, dy) = tip(a), tip(b)
            return min(math.hypot(ax + (cx - ax) * i - bx - (dx - bx) * j,
                                  ay + (cy - ay) * i - by - (dy - by) * j)
                       for i in steps for j in steps) < 0.5 * max(a["w"], b["w"])

        crowded = [a for a in arrows
                   if any(o is not a and meet(a, o) for o in arrows)]
        for a in crowded:
            a["q"] = tip(a, back=2.0)
        for a in arrows:
            end = tip(a)
            del a["u"]
            box = f["box"]
            for x, y in (a["p"], end):
                box = [min(box[0], x), min(box[1], y),
                       max(box[2], x), max(box[3], y)]
            f["box"] = box
        if arrows:
            f["arrows"] = arrows
            count += len(arrows)
    return count


def _map_lifts(floors: list) -> tuple:
    """Give each elevator its "to": the other floors on the map that it stops
    at, by their place in the list, the lowest first.

    The curator can list them ("to": [floor, ...] on the elevator). Without
    that they are worked out from the floors that were lined up: an elevator
    stops at each of those floors that has an elevator in the same place, to
    within half a car. Half a car is half the size of the outline or half
    the way to the next elevator on the floor, whichever is less; an elevator
    with neither goes by a hundredth of the floor's diagonal. An elevator on
    a floor that was not lined up gets none unless the curator lists them.
    Returns how many elevators there are, and how many of them stop at
    another floor."""
    cars = []           # for each floor: [area, x, y, reach] for each elevator
    for f in floors:
        mine = []
        for a in f["areas"]:
            if a["kind"] != "elevator":
                continue
            pts = a.get("points")
            if pts:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                x, y = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
                size = math.sqrt(abs(sum(
                    p[0] * q[1] - q[0] * p[1]
                    for p, q in zip(pts, pts[1:] + pts[:1]))) / 2)
            else:
                (x, y), size = a["at"], 0.0
            mine.append([a, x, y, size])
        box = f["box"]
        for c in mine:
            gaps = [math.hypot(c[1] - o[1], c[2] - o[2])
                    for o in mine if o is not c]
            sizes = [v for v in (c[3], min(gaps, default=0.0)) if v > 0]
            c[3] = (min(sizes) / 2 if sizes else
                    0.01 * math.hypot(box[2] - box[0], box[3] - box[1]))
        cars.append(mine)

    total = linked = 0
    for fi, f in enumerate(floors):
        for a, x, y, reach in cars[fi]:
            total += 1
            names = a.pop("stops", None)
            stops = set()
            if names is not None:
                for name in names:
                    to = _map_floor_named(floors, fi, name)
                    if to is None:
                        print(f"[map] note: elevator on {f['floor']!r} stops "
                              f"at {name!r}, which is not a floor on the map")
                    else:
                        stops.add(to)
            elif f.get("with") is not None:
                for gi, g in enumerate(floors):
                    if gi != fi and g.get("with") == f["with"] and any(
                            math.hypot(x - ox, y - oy) <= min(reach, other)
                            for _, ox, oy, other in cars[gi]):
                        stops.add(gi)
            if stops:
                a["to"] = sorted(stops)
                linked += 1
    return total, linked


def _map_align_floors(floors: list) -> None:
    """Line up the floors of a building that say how: each floor's "align"
    names points that sit above one another from floor to floor (an elevator
    shaft, a stairwell, a corner of the building). The first such floor of a
    building stays as it is, and every later one is moved and scaled, never
    turned, so that the points it shares with the floors already placed fall
    on theirs. A floor therefore need not share a point with the first one: a
    mezzanine can hang on the floor next to it, by a stair that goes no
    further. Floors lined up this way get the mark "with", which makes the app
    show them in one frame, so that paging between them keeps everything in
    place. A floor whose points do not fit is left as it is, and the log says
    so."""
    first: dict = {}
    placed: dict = {}    # building -> {point name: where it is in the frame}
    for f in floors:
        mine = f.get("align")
        if not mine:
            continue
        ref = first.setdefault(f["building"], f)
        pool = placed.setdefault(f["building"], dict(mine))
        if ref is f:
            continue
        names = sorted(set(mine) & set(pool))
        if not names:
            print(f"[map] WARNING: {f['floor']!r} shares no alignment point "
                  f"with the floors before it; left as it is")
            continue
        src = [mine[k] for k in names]
        dst = [pool[k] for k in names]
        n = len(names)
        sx, sy = sum(p[0] for p in src) / n, sum(p[1] for p in src) / n
        dx, dy = sum(p[0] for p in dst) / n, sum(p[1] for p in dst) / n
        num = sum((x - sx) * (u - dx) + (y - sy) * (v - dy)
                  for (x, y), (u, v) in zip(src, dst))
        den = sum((x - sx) ** 2 + (y - sy) ** 2 for x, y in src)
        scale = num / den if den > 0 and num > 0 else 1.0
        tx, ty = dx - scale * sx, dy - scale * sy
        miss = max(math.hypot(scale * x + tx - u, scale * y + ty - v)
                   for (x, y), (u, v) in zip(src, dst))
        seen = [p for a in ref["areas"] for p in a.get("points") or []]
        size = (math.hypot(max(p[0] for p in seen) - min(p[0] for p in seen),
                           max(p[1] for p in seen) - min(p[1] for p in seen))
                if seen else 0.0)
        if miss > 0.02 * size:
            print(f"[map] WARNING: the alignment points of {f['floor']!r} do "
                  f"not fit those of the floors before it (off by "
                  f"{miss:.1f}); left as it is")
            continue

        def move(p):
            return [round(scale * p[0] + tx, 1), round(scale * p[1] + ty, 1)]

        for a in f["areas"]:
            if "points" in a:
                a["points"] = [move(p) for p in a["points"]]
            if "holes" in a:
                a["holes"] = [[move(p) for p in h] for h in a["holes"]]
            if "at" in a:
                a["at"] = move(a["at"])
            if "to" in a:
                a["to"] = [[name, move(at)] for name, at in a["to"]]
        for name, (x, y) in mine.items():
            pool.setdefault(name, (scale * x + tx, scale * y + ty))
        f["with"] = ref["with"] = id(ref)
        print(f"[map] {f['floor']!r} is lined up with {ref['floor']!r} on "
              f"{n} point(s), to within {miss:.1f}")


def _load_venue_maps(data: dict):
    """The raw floor list the processor supplied under "maps", or None."""
    raw = data.get("maps")
    return raw if isinstance(raw, list) and raw else None


def _resolve_venue_maps(data: dict) -> None:
    """Turn the curator's mapping into data["maps"] for the app (or remove the
    key when there is no usable map). See the section comment above."""
    raw = _load_venue_maps(data)
    data.pop("maps", None)
    if not raw:
        return

    # Every distinct location the program uses, in program order.
    locations: list = []

    def note(item):
        loc = (item.get("location") or "").strip()
        if loc and loc not in locations:
            locations.append(loc)

    for s in data.get("sessions") or []:
        note(s)
        for t in s.get("talks") or []:
            note(t)
    for t in data.get("talks") or []:
        note(t)

    floors, rooms = [], []
    for fi, f in enumerate(raw):
        if not isinstance(f, dict):
            continue
        areas = []
        given = f.get("areas") or []
        align = _map_align_points(f.get("align"))
        if isinstance(f.get("plan"), dict):
            # This floor names a floor plan in data/ and its areas give a
            # point each: take their outlines from the plan's drawing.
            import venue_map_vector
            given = venue_map_vector.fill_floor(f, DATA_DIR)
        if f.get("straighten"):
            # The floor is drawn at a slant: its coordinates are put square.
            # (fill_floor has done that already for a floor with a plan.)
            import venue_map_vector
            quiet = isinstance(f.get("plan"), dict)
            ways = venue_map_vector.straightener(
                f["straighten"], (lambda *a: None) if quiet else print)
            if ways:
                if not quiet:
                    given = venue_map_vector.straighten_areas(
                        [a for a in given if isinstance(a, dict)], ways[0])
                align = {k: tuple(ways[0](p)) for k, p in align.items()}
        for a in given:
            if not isinstance(a, dict) or a.get("kind") not in _MAP_KINDS:
                print(f"[map] WARNING: skipped an area of unknown kind "
                      f"{a.get('kind') if isinstance(a, dict) else a!r}")
                continue
            area = {"kind": a["kind"]}
            name = str(a.get("name") or "").strip()
            if name:
                area["name"] = name
            pts = _map_ring(a.get("points"))
            if pts:
                area["points"] = pts
                holes = [h for h in (_map_ring(x) for x in a.get("holes") or []) if h]
                if holes:
                    area["holes"] = holes
            at = a.get("at")
            if isinstance(at, (list, tuple)) and len(at) == 2:
                try:
                    area["at"] = [round(float(at[0]), 1), round(float(at[1]), 1)]
                except (TypeError, ValueError):
                    pass
            if "points" not in area and "at" not in area:
                print(f"[map] WARNING: skipped a {a['kind']} with no usable "
                      "points")
                continue
            if area["kind"] == "restroom":
                who = str(a.get("who") or "").strip().lower()
                if who in ("women", "men"):
                    area["who"] = who
            if area["kind"] in ("stairs", "escalator") and "points" in area:
                ways = _map_ways(a.get("to"))
                if ways:
                    area["to"] = ways
            if area["kind"] == "elevator" and isinstance(
                    a.get("to"), (list, tuple, str)):
                # The floors it stops at, by name: see _map_lifts.
                area["stops"] = _map_short_names(a["to"])
            if area["kind"] == "room":
                if "points" not in area or not name:
                    print("[map] WARNING: skipped a room without a name or an "
                          "outline")
                    continue
                rooms.append(((len(floors), len(areas)), name,
                              [str(x) for x in a.get("locations") or []]))
                if a.get("always") is True:
                    area["always"] = True
            areas.append(area)
        floors.append({"building": str(f.get("building") or "").strip(),
                       "floor": str(f.get("floor") or "").strip(),
                       "areas": areas,
                       "align": align})
        for key in ("building_short", "floor_short"):
            shorter = _map_short_names(f.get(key))
            if shorter:
                floors[-1][key] = shorter
    # A building's shorter names are given once, on any one of its floors.
    shorter = {}
    for f in floors:
        if "building_short" in f:
            shorter.setdefault(f["building"], f["building_short"])
    for f in floors:
        if f["building"] in shorter:
            f["building_short"] = shorter[f["building"]]
    _map_align_floors(floors)

    # Link locations to rooms. A location that matches rooms on several floors
    # goes to the floor with the most of them (the first, on a tie).
    matched = _map_match_locations(rooms, locations)
    for loc, keys in matched.items():
        per_floor: dict = {}
        for fi, ai in keys:
            per_floor.setdefault(fi, []).append(ai)
        fi = max(per_floor, key=lambda k: (len(per_floor[k]), -k))
        for ai in per_floor[fi]:
            floors[fi]["areas"][ai].setdefault("locs", []).append(loc)

    out = []
    for f in floors:
        kept = []
        for a in f["areas"]:
            # A room no location names is left off, unless the map says to
            # show it all the same ("always"). The app draws such a room
            # plain, as one the conference does not use.
            always = a.pop("always", False)
            if a["kind"] == "room" and not a.get("locs") and not always:
                print(f"[map] note: room {a['name']!r} matches no location in "
                      "the program; left off the map")
                continue
            kept.append(a)
        if not any(a["kind"] == "room" for a in kept):
            continue
        xs, ys = [], []
        for a in kept:
            for p in a.get("points") or ([a["at"]] if "at" in a else []):
                xs.append(p[0])
                ys.append(p[1])
            if "points" in a and (a["kind"] != "hall" or a.get("name")):
                a["c"], a["r"], a["hw"] = _map_label_spot(
                    a["points"], a.get("holes") or [])
            if "points" in a and "at" in a:
                del a["at"]
        f["areas"] = kept
        f["box"] = [min(xs), min(ys), max(xs), max(ys)]
        out.append(f)
    # The arrows along the stairs name floors by their place in this list.
    n_arrows = _map_arrows(out)
    # So do the elevators, for the floors they stop at. This needs the marks
    # of the floors that were lined up, which go next.
    n_lifts, n_linked = _map_lifts(out)
    # Floors that were lined up share one frame: the box round all of them.
    for f in out:
        f.pop("align", None)
        mark = f.pop("with", None)
        if mark is not None:
            group = [g for g in out if g is f or g.get("with") == mark]
            f["frame"] = [min(g["box"][0] for g in group), min(g["box"][1] for g in group),
                          max(g["box"][2] for g in group), max(g["box"][3] for g in group)]
            f["with"] = mark
    for f in out:
        f.pop("with", None)
        if "frame" in f:
            f["box"] = f.pop("frame")

    unmatched = [loc for loc in locations if loc not in matched]
    if not out:
        print("[map] WARNING: no mapped room matches a program location; the "
              "app is built without a map")
        return
    data["maps"] = out
    n_rooms = sum(1 for f in out for a in f["areas"] if a["kind"] == "room")
    n_unused = sum(1 for f in out for a in f["areas"]
                   if a["kind"] == "room" and not a.get("locs"))
    print(f"[map] {len(out)} floor(s), {n_rooms} room(s)"
          + (f" ({n_unused} not used by the program)" if n_unused else "") + "; "
          f"{len(matched)}/{len(locations)} program locations are on the map")
    if n_arrows:
        print(f"[map] {n_arrows} arrow(s) along stairs and escalators")
    if n_lifts:
        print(f"[map] {n_linked} of {n_lifts} elevator(s) stop at another "
              "floor of the map")
    if unmatched:
        print("[map] not on the map: " + "; ".join(unmatched))


def _report_timezone(data: dict) -> None:
    """Say which time zone the program's times are in ("timezone" in the data,
    an IANA name such as "Europe/Zurich"), and drop one that is not a zone the
    app could use, so the app falls back to the viewer's own clock."""
    zone = data.get("timezone")
    if not zone:
        print('[time] the data names no "timezone": "now" will follow each '
              "viewer's own clock, right only in the conference's time zone.")
        return
    ok = isinstance(zone, str) and re.fullmatch(
        r"[A-Za-z_]+(?:/[A-Za-z0-9_+\-]+){1,2}|UTC", zone.strip()) is not None
    if ok:
        try:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            try:
                ZoneInfo(zone.strip())
            except ZoneInfoNotFoundError:
                # No zone database on this machine (or a name it lacks): the
                # shape is right, so leave it to the browser.
                pass
            except (ValueError, OSError):
                ok = False
        except ImportError:
            pass
    if not ok:
        print(f'[time] WARNING: "timezone" {zone!r} is not a zone name like '
              '"America/Chicago"; ignoring it.')
        data.pop("timezone", None)
        return
    data["timezone"] = zone.strip()
    print(f"[time] program times are in {data['timezone']}")


def main() -> None:
    conference_name = (_DATA.get("conference_name") or "").strip() or "Conference"
    print(f"[title] conference name: {conference_name!r}")
    _report_timezone(_DATA)
    print(f"[load] {len(_DATA.get('sessions', []))} sessions, "
          f"{len(_DATA.get('talks', []))} talks from data JSON.")
    n_hid_s = sum(1 for s in _DATA.get("sessions", []) if s.get("hidden"))
    n_hid_t = sum(1 for t in _DATA.get("talks", []) if t.get("hidden"))
    if n_hid_s or n_hid_t:
        print(f"[hidden] {n_hid_s} session(s) and {n_hid_t} talk(s) start "
              f"off hidden.")

    data = enrich_affiliations(_DATA)

    # Resolve each item's human-facing `code` (synthesizing where the conference
    # assigns none) and assign each item its opaque id. The app DISPLAYS `code`
    # and KEYS off `id`; this pass is what decouples the two. See the function.
    _resolve_display_codes_and_ids(data)

    # Venue map (optional): link the mapped rooms to the program's locations
    # and hand the app its floors. See _resolve_venue_maps.
    _resolve_venue_maps(data)

    # Drop fields the frontend never reads before serializing into the HTML.
    # These are carried through the input JSON (and used by the Python side
    # during enrichment) but the app's JS does not access them, so shipping
    # them just inflates the payload. Done with a shallow copy so _DATA itself
    # is untouched.
    #   - "affiliation_sources": only consumed Python-side by
    #     build_affiliation_map.py to learn short labels; already used by the
    #     time we get here, and the JS never references DATA.affiliation_sources.
    #   - talks[].presenter: normalized by normalize_names_in_data for
    #     cleanliness but the app renders "speaker" (and authors), never
    #     "presenter". Verified: no JS path reads t.presenter.
    #   - talks[].number: not referenced from JS anymore. The visible "talk
    #     code" in the top bar now comes from item.code (resolved/synthesized in
    #     _resolve_display_codes_and_ids), not item.id or item.number.
    #   - talks[].institutions_may_dedup: a build-time hint consumed once by
    #     enrich_affiliations to decide whether to collapse duplicate
    #     institutions. It has done its job by this point.
    data = dict(data)
    data.pop("affiliation_sources", None)
    _DROP_TALK_FIELDS = ("presenter", "number", "institutions_may_dedup")
    if data.get("talks"):
        data["talks"] = [
            {k: v for k, v in t.items() if k not in _DROP_TALK_FIELDS}
            for t in data["talks"]
        ]

    json_blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    # Build the DATA initializer + the optional decoder block.
    #   COMPRESS_DATA on : DATA is a base64 raw-DEFLATE payload, inflated once
    #                      at startup by the vendored synchronous tiny-inflate.
    #   COMPRESS_DATA off: DATA is the plain JSON literal (readable/debuggable).
    # The decoder block is spliced in BEFORE minify (so its own comments get
    # stripped with everything else); the DATA payload is spliced in AFTER
    # minify (so the stripper never scans conference data). When compressing,
    # the payload is pure base64 [A-Za-z0-9+/=] — no "</" can occur — so the
    # </script> escaping the literal path needs is unnecessary there.
    if COMPRESS_DATA:
        raw = json_blob.encode("utf-8")
        co = zlib.compressobj(9, zlib.DEFLATED, -15)   # -15 => raw DEFLATE
        comp = co.compress(raw) + co.flush()
        b64 = base64.b64encode(comp).decode("ascii")
        data_init = f'__decodeData("{b64}", {len(raw)})'
        decoder_block = DECODER_BLOCK + "\n\n"
        print(f"[compress] DATA {len(raw):,} -> {len(b64):,} b64 bytes "
              f"({100 * len(b64) / len(raw):.1f}% of original).")
    else:
        # Plain literal. Escape "</" so an embedded "</script>" in the data
        # can't terminate the script element early.
        data_init = json_blob.replace("</", r"<\/")
        decoder_block = ""

    # Build the embedded-papers markup for the _papers variant of the build (one
    # inert element per paper, placed at the end of <body> so the page renders
    # before the bytes are read). In the normal build PAPERS_MODE is off and the
    # placeholder collapses to an empty string — no elements, no app change.
    papers_blobs = _build_papers_blobs(data) if PAPERS_MODE else ""

    template = HTML_TEMPLATE.replace("__DECODER_BLOCK__", decoder_block)

    # The wide/narrow breakpoints are build constants, not conference data.
    # They go in first, so that the code minifier below is given real media
    # queries and not placeholder tokens.
    template = (template
                .replace("__WIDE_QUERY__", WIDE_QUERY)
                .replace("__NARROW_QUERY__", NARROW_QUERY))

    # Minify the TEMPLATE, before the DATA payload is spliced in, so neither
    # step ever sees the conference data and only the tiny placeholder tokens
    # remain to fill: comments first, then (MINIFY_CODE) the code itself.
    # No-op when MINIFY is False.
    if MINIFY:
        before = len(template)
        template = minify_html(template)
        print(f"[minify] template {before:,} -> {len(template):,} bytes "
              f"({100 * (before - len(template)) / before:.1f}% smaller).")
        if MINIFY_CODE:
            before = len(template)
            template = minify_code(template)
            if len(template) != before:
                print(f"[minify] code {before:,} -> {len(template):,} bytes "
                      f"({100 * (before - len(template)) / before:.1f}% "
                      "smaller).")

    # Splice DATA last.
    html = template
    html = html.replace(
        "__BODY_DATA__",
        ' data-empty-style="hatch"' if SESSIONS_EMPTY_HATCHING else "")
    html = html.replace("__DATA_INIT__", data_init)
    html = html.replace("__PAPERS_BLOBS__", papers_blobs)
    safe_name = (conference_name.replace("&", "&amp;")
                                 .replace("<", "&lt;")
                                 .replace(">", "&gt;"))
    html = html.replace("__CONFERENCE_NAME__", safe_name)
    favicon_href = ("data:image/svg+xml;base64,"
                    + base64.b64encode(FAVICON_SVG.encode("utf-8")).decode("ascii"))
    html = html.replace("__FAVICON_HREF__", favicon_href)
    OUTPUT_HTML.write_text(html, encoding="utf-8")
    size_kb = OUTPUT_HTML.stat().st_size / 1024
    print(f"[write] {OUTPUT_HTML} ({size_kb:,.1f} KB)")


if __name__ == "__main__":
    main()