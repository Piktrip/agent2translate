"""Adds glyphs the Episode I fonts lack (the German ß) to a free cell of the
proportional block, either from the project's own glyph files (put_glyph:
our drawing, may be shared in a language pack) or by copying them from
another Xenosaga font (Episode II's font0.us / font1.us, read from the user's
disc, never stored or shared) and adjusting the stroke to the target face.

Glyph file: text, '#' comments, "metrics LEFT RIGHT", then 24 rows "|....|"
of 20 pixels, ' ' '.' ':' '#' = grey levels 0-3."""
from __future__ import annotations

from . import disc as discmod
from . import fontimg as F

EP2_FONTS = {0: "font0.us", 1: "font1.us"}


def read_ep2_font(iso: str, which: int) -> bytes:
    d = discmod.Disc(iso)
    f, t = d.archives["00"]
    for af in discmod.walk_directory_v2(t, "00", f.lba):
        if af.path == EP2_FONTS[which]:
            d.f.seek(af.abs_lba * discmod.SECTOR)
            return d.f.read(af.stored)
    raise FileNotFoundError(f"{EP2_FONTS[which]} not found on {iso}")


def _restyle(cell, bold: bool):
    """font1 (thin) uses grey levels 0, 1, 3: lift 2 to 3. font0 (bold):
    widen every stroke by one pixel to the right and lift the levels."""
    h, w = len(cell), len(cell[0])
    out = [row[:] for row in cell]
    if bold:
        for y in range(h):
            for x in range(w - 1, 0, -1):
                out[y][x] = max(cell[y][x], cell[y][x - 1])
        lift = {0: 0, 1: 2, 2: 3, 3: 3}
    else:
        lift = {0: 0, 1: 1, 2: 3, 3: 3}
    return [[lift[v] for v in row] for row in out]


def patch_font(ep1_tex: bytes, ep2_font: bytes, which: int, glyph: int, escape: int) -> bytes:
    data = F.transplant(ep1_tex, ep2_font, src_glyph=glyph, dst_escape=escape)
    font = F._decode_font(data)
    cell_no = F._ESCAPE_BASE + escape
    bold = which == 0
    font.set_cell(cell_no, _restyle(font.cell(cell_no), bold))
    slot = F._escape_slot(escape)
    left, right = font.metrics[slot]
    if bold:
        font.metrics[slot] = (left, min(19, right + 1))
    return F.encode_font(font, data)


GREYS = " .:#"


def load_glyph(path):
    """(rows, (left, right)) from a glyph file."""
    rows, metrics = [], None
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if line.startswith("metrics"):
            metrics = tuple(int(v) for v in line.split()[1:3])
        elif line.startswith("|"):
            body = line[1:line.rindex("|")]
            if len(body) != F._CELL_W or any(c not in GREYS for c in body):
                raise ValueError(f"{path}: rows need {F._CELL_W} pixels of {GREYS!r}: {line!r}")
            rows.append([GREYS.index(c) for c in body])
    if len(rows) != F._CELL_H or not metrics:
        raise ValueError(f"{path}: need {F._CELL_H} rows and a metrics line")
    return rows, metrics


def put_glyph(ep1_tex: bytes, rows, metrics, escape: int) -> bytes:
    """Draws a glyph into escape cell #escape with its proportional metrics."""
    font = F._decode_font(ep1_tex)
    font.set_cell(F._ESCAPE_BASE + escape, rows)
    font.metrics[F._escape_slot(escape)] = tuple(metrics)
    return F.encode_font(font, ep1_tex)
