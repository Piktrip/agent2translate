"""Read and write the four 2-bit kanji sheets in a Xenosaga Episode I font.tex."""

import argparse
import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from struct import iter_unpack, unpack_from

type _Path = str | PathLike[str]
type _Cell = list[list[int]]

_CELL_W, _CELL_H = 20, 24
_SHEET_W, _SHEET_H = 32 * _CELL_W, 32 * _CELL_H
_ESCAPE_BASE = 3776
_METRICS_OFFSET = 0x78040
_METRIC_COUNT, _EP2_METRIC_COUNT = 256, 384
_FILE_SIZE = _METRICS_OFFSET + 2 * _METRIC_COUNT
_EP2_FILE_SIZE = _METRICS_OFFSET + 2 * _EP2_METRIC_COUNT
_GS_SIZE = 4 * 1024 * 1024
_WORDS_PER_BLOCK = 64
_WORDS_PER_PAGE = 32 * _WORDS_PER_BLOCK
_TEXTURES = ((0x20, 0x3820), (0x3C040, 0x3C00))
_ASCII = " .+#"

# GS block order (y, x) from the page layouts in the GS User's Manual,
# also published as blockTable32 and blockTable4 in PCSX2's GSTables.cpp.
_BLOCK32 = (
    (0, 1, 4, 5, 16, 17, 20, 21),
    (2, 3, 6, 7, 18, 19, 22, 23),
    (8, 9, 12, 13, 24, 25, 28, 29),
    (10, 11, 14, 15, 26, 27, 30, 31),
)
_BLOCK4 = tuple(zip(*_BLOCK32))


def _column32(x: int, y: int) -> int:
    # Word offsets within an 8x8 block, four columns of two rows each.
    return (x & 1) | ((y & 1) << 1) | ((x & 6) << 1) | ((y & 6) << 3)


def _column4(x: int, y: int) -> int:
    # Nibble offsets within a 32x16 block, four columns of four rows each.
    # Address bit 6 flips the two groups of four words according to the
    # column parity and the row's half within that column.
    return (
        ((y & 2) >> 1)
        | ((x & 24) >> 2)
        | ((x & 1) << 3)
        | ((y & 1) << 4)
        | ((x & 2) << 4)
        | ((((x >> 2) ^ (y >> 1) ^ (y >> 2)) & 1) << 6)
        | ((y & 12) << 5)
    )


# Offsets within one GS page. PSMCT32 offsets are in words. PSMT4 offsets
# select one of eight nibbles per word and are decoded to byte lanes below.
_PAGE32 = tuple(
    tuple(_BLOCK32[y // 8][x // 8] * _WORDS_PER_BLOCK + _column32(x % 8, y % 8)
          for x in range(64))
    for y in range(32)
)
_PAGE4 = tuple(
    tuple(_BLOCK4[y // 16][x // 32] * (_WORDS_PER_BLOCK * 8) + _column4(x % 32, y % 16)
          for x in range(128))
    for y in range(128)
)


def _psmct32_addresses(bp: int) -> Iterator[int]:
    """VRAM byte addresses of the words, in file order."""
    bw = 5  # Units of 64 pixels. A PSMCT32 page is 64x32 pixels.
    for y in range(192):
        page_y, row = divmod(y, 32)
        for page_x in range(bw):
            base_word = bp * _WORDS_PER_BLOCK + (page_y * bw + page_x) * _WORDS_PER_PAGE
            for dx in _PAGE32[row]:
                yield (base_word + dx) * 4


def _upload_psmct32(vram: bytearray, data: bytes, offset: int, bp: int) -> None:
    for addr in _psmct32_addresses(bp):
        vram[addr:addr + 4] = data[offset:offset + 4]
        offset += 4


def _download_psmct32(vram: bytearray, data: bytearray, offset: int, bp: int) -> None:
    for addr in _psmct32_addresses(bp):
        data[offset:offset + 4] = vram[addr:addr + 4]
        offset += 4


def _psmt4_addresses(bp: int) -> Iterator[tuple[int, int]]:
    """VRAM byte addresses and nibble shifts, in row-major sheet order."""
    bw = 10  # Units of 64 pixels. A PSMT4 page is 128x128 pixels.
    pages_wide = bw // 2
    for y in range(_SHEET_H):
        page_y, row = divmod(y, 128)
        for page_x in range(pages_wide):
            base_byte = (bp * _WORDS_PER_BLOCK
                         + (page_y * pages_wide + page_x) * _WORDS_PER_PAGE) * 4
            for nibble in _PAGE4[row]:
                yield base_byte + (nibble >> 1), (nibble & 1) * 4


def _read_psmt4(vram: bytearray, bp: int) -> tuple[bytearray, bytearray]:
    low, high = (bytearray(_SHEET_W * _SHEET_H) for _ in range(2))
    for i, (addr, shift) in enumerate(_psmt4_addresses(bp)):
        value = vram[addr] >> shift
        # The two CLUTs select the lower/higher two bits of the nibble.
        low[i] = value & 3
        high[i] = (value >> 2) & 3
    return low, high


def _write_psmt4(vram: bytearray, bp: int, low: bytearray, high: bytearray) -> None:
    for i, (addr, shift) in enumerate(_psmt4_addresses(bp)):
        value = low[i] | (high[i] << 2)
        vram[addr] = (vram[addr] & ~(15 << shift)) | (value << shift)


@dataclass(slots=True)
class Font:
    """Four row-major 640x768 sheets and the raw slot-indexed metrics."""

    sheets: list[bytearray]
    metrics: list[tuple[int, int]]

    def _cell_location(self, n: int) -> tuple[bytearray, int]:
        if not 0 <= n < 4096:
            raise IndexError(f"cell index out of range: {n}")
        x = (n & 31) * _CELL_W
        y = ((n >> 5) & 31) * _CELL_H
        return self.sheets[n >> 10], y * _SHEET_W + x

    def cell(self, n: int) -> _Cell:
        """Return the 24 rows of 20 grey levels for a physical cell index."""
        sheet, start = self._cell_location(n)
        return [list(sheet[i:i + _CELL_W])
                for i in range(start, start + _CELL_H * _SHEET_W, _SHEET_W)]

    def set_cell(self, n: int, rows: Iterable[Iterable[int]]) -> None:
        """Replace a physical cell with 24 rows of 20 grey levels (0–3)."""
        sheet, start = self._cell_location(n)
        pixels = [bytes(iter(row)) for row in rows]
        if len(pixels) != _CELL_H or any(len(row) != _CELL_W for row in pixels):
            raise ValueError(f"expected {_CELL_H} rows of {_CELL_W} pixels")
        if any(max(row) > 3 for row in pixels):
            raise ValueError("grey levels must be between 0 and 3")
        for y, row in enumerate(pixels):
            offset = start + y * _SHEET_W
            sheet[offset:offset + _CELL_W] = row

    def escape_glyph(self, xx: int) -> _Cell:
        """Return the cell for hexadecimal escape #xx (argument as an int)."""
        if not 0 <= xx < 256:
            raise IndexError(f"escape byte out of range: {xx}")
        return self.cell(_ESCAPE_BASE + xx)


def load_font(path: _Path) -> Font:
    """Load a 492,096-byte kanji TEX file without any imaging dependencies."""
    data = Path(path).read_bytes()
    if len(data) != _FILE_SIZE:
        raise ValueError(f"{path}: expected {_FILE_SIZE:,} bytes, got {len(data):,}")
    return _decode_font(data)


def _decode_font(data: bytes) -> Font:
    vram = bytearray(_GS_SIZE)
    for offset, base in _TEXTURES:
        _upload_psmct32(vram, data, offset, base)

    sheets = []
    for _, base in _TEXTURES:
        sheets.extend(_read_psmt4(vram, base))
    return Font(sheets, list(iter_unpack("BB", data[_METRICS_OFFSET:])))


def encode_font(font: Font, original_bytes: bytes) -> bytes:
    """Serialize an Episode I font, preserving the original GS packet headers."""
    if len(original_bytes) != _FILE_SIZE:
        raise ValueError(f"expected {_FILE_SIZE:,} Episode I bytes, got {len(original_bytes):,}")
    if len(font.sheets) != 4 or any(len(s) != _SHEET_W * _SHEET_H for s in font.sheets):
        raise ValueError(f"expected four {_SHEET_W}x{_SHEET_H} sheets")
    if any(max(sheet) > 3 for sheet in font.sheets):
        raise ValueError("grey levels must be between 0 and 3")
    if len(font.metrics) != _METRIC_COUNT:
        raise ValueError(f"expected {_METRIC_COUNT} metric pairs")
    metrics = bytes(value for left, right in font.metrics for value in (left, right))

    data = bytearray(original_bytes)
    vram = bytearray(_GS_SIZE)
    for i, (offset, base) in enumerate(_TEXTURES):
        _write_psmt4(vram, base, *font.sheets[2 * i:2 * i + 2])
        _download_psmct32(vram, data, offset, base)
    data[_METRICS_OFFSET:] = metrics
    return bytes(data)


def _escape_slot(xx: int) -> int:
    """Map a physical escape to its xglFontCheckProportional metrics slot."""
    row, col = divmod(xx, 32)
    row = ~row & 7
    if row < 2:
        row ^= 1
    return row * 32 + col


def transplant(dst_tex_bytes: bytes, src_font_bytes: bytes, src_glyph: int = 351,
               dst_escape: int = 0x1F) -> bytes:
    """Copy an Episode II cell and its width into an Episode I escape."""
    if len(dst_tex_bytes) != _FILE_SIZE:
        raise ValueError(f"expected {_FILE_SIZE:,} Episode I bytes, got {len(dst_tex_bytes):,}")
    if len(src_font_bytes) != _EP2_FILE_SIZE:
        raise ValueError(f"expected {_EP2_FILE_SIZE:,} Episode II bytes, got {len(src_font_bytes):,}")
    if not 0 <= src_glyph < _EP2_METRIC_COUNT:
        raise IndexError(f"Episode II glyph index out of range: {src_glyph}")
    if not 0 <= dst_escape < _METRIC_COUNT:
        raise IndexError(f"escape byte out of range: {dst_escape}")

    src = _decode_font(src_font_bytes[:_FILE_SIZE])
    dst = _decode_font(dst_tex_bytes)
    # Read the metrics from the full donor file. Its last 128 entries lie
    # beyond the truncated image, and its entries are indexed by cell.
    metric = unpack_from("BB", src_font_bytes, _METRICS_OFFSET + 2 * src_glyph)
    dst.set_cell(_ESCAPE_BASE + dst_escape, src.cell(src_glyph))
    dst.metrics[_escape_slot(dst_escape)] = metric
    return encode_font(dst, dst_tex_bytes)


def _glyph_png_image(cell: _Cell, *, transparent: bool = False):
    from PIL import Image

    if transparent:
        pixels = bytes(channel for row in cell for level in row
                       for channel in (level * 85, 255 if level else 0))
        return Image.frombytes("LA", (_CELL_W, _CELL_H), pixels)
    return Image.frombytes("L", (_CELL_W, _CELL_H),
                           bytes(level * 85 for row in cell for level in row))


def render_chart(font: Font, out_png: _Path) -> None:
    """Save all 256 escapes, labeled in order, as an 8x32 PNG chart."""
    from PIL import Image, ImageDraw, ImageFont

    scale = 3
    glyph_size = (_CELL_W * scale, _CELL_H * scale)
    tile_w, tile_h = glyph_size[0] + 8, glyph_size[1] + 24
    image = Image.new("L", (32 * tile_w + 1, 8 * tile_h + 1), 51)
    draw = ImageDraw.Draw(image)
    label_font = ImageFont.load_default(size=15)
    for xx in range(256):
        row, col = divmod(xx, 32)
        x, y = col * tile_w, row * tile_h
        draw.rectangle((x + 1, y + 1, x + tile_w - 1, y + tile_h - 1), fill=0)
        glyph = _glyph_png_image(font.escape_glyph(xx))
        image.paste(glyph.resize(glyph_size, Image.Resampling.NEAREST), (x + 4, y + 3))
        draw.text((x + tile_w // 2, y + tile_h - 10), f"#{xx:02X}",
                  fill=225, font=label_font, anchor="mm")
    image.save(out_png, format="PNG")


def render_text_cells(font: Font, cells: Iterable[int], out_png: _Path) -> None:
    """Save a single line of physical cell numbers at native size, untrimmed."""
    from PIL import Image

    cells = list(cells)
    image = Image.new("LA", (max(1, len(cells) * _CELL_W), _CELL_H))
    for i, n in enumerate(cells):
        image.paste(_glyph_png_image(font.cell(n), transparent=True), (i * _CELL_W, 0))
    image.save(out_png, format="PNG")


# Fingerprints of five cells from text-and-fonts.md, "Glyph examples": the
# SHA-256 (first 16 hex digits) of rows 3 to 21 as ASCII art (_ascii_rows),
# joined with newlines. Hashes, not pixels: the repo carries no game graphics.
_EXAMPLE_CELLS = {
    (0, 283): "2075f828c2085a1b",
    (0, 622): "75f62ebb1c73ffac",
    (0, 3979): "b57da41f2ad2d703",
    (1, 3979): "9487623b6caa899e",
    (1, 3816): "dedc148a5f3dc665",
}


def _ascii_rows(cell: _Cell) -> list[str]:
    return ["".join(_ASCII[level] for level in row) for row in cell]


def selftest(data_dir: _Path | None = None) -> None:
    """Check documented bitmaps and metrics and byte-exact Episode I round trips."""
    if data_dir is None:
        data_dir = Path(__file__).resolve().parents[3] / "projects/xenosaga/work/ep1/data"
    fonts = []
    for i in range(2):
        path = Path(data_dir) / f"font{i}.tex"
        original = path.read_bytes()
        font = load_font(path)
        if encode_font(font, original) != original:
            raise AssertionError(f"{path}: decode/encode round trip changed file bytes")
        fonts.append(font)
    for (font_i, cell_n), expected in _EXAMPLE_CELLS.items():
        rows = _ascii_rows(fonts[font_i].cell(cell_n))[3:22]
        actual = hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]
        if actual != expected:
            raise AssertionError(f"font{font_i} cell {cell_n}: glyph hash {actual} != {expected}")

    for font_i, font in enumerate(fonts):
        for xx in range(_METRIC_COUNT):
            slot = _escape_slot(xx)
            metric = font.metrics[slot]
            cell_n = _ESCAPE_BASE + xx
            ink = [x for x, column in enumerate(zip(*font.cell(cell_n))) if any(column)]
            if metric[0] == 0:
                # The engine treats (0, 19) as unset, even on three full-width bars.
                expected = (0, 19)
                if bool(ink) != (slot in (102, 143, 144)):
                    raise AssertionError(f"font{font_i} slot {slot}: unexpected ink for unset metric")
                if ink:
                    expected = (ink[0], ink[-1])
            else:
                expected = (ink[0], ink[-1]) if ink else None
            if metric != expected:
                raise AssertionError(f"font{font_i} slot {slot}, cell {cell_n}: {metric} != {expected}")


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("font", type=Path, nargs="?", help="path to font0.tex or font1.tex")
    parser.add_argument("--chart", type=Path, metavar="PNG", help="render the #00–#FF glyph chart")
    parser.add_argument("--cell", type=int, metavar="N", help="print cell N (0–4095) as ASCII art")
    parser.add_argument("--selftest", action="store_true", help="verify the workspace font files")
    parser.add_argument("--transplant", type=Path, nargs=3,
                        metavar=("SRC_US", "DST_TEX", "OUT_TEX"),
                        help="copy an Episode II glyph into an Episode I escape")
    parser.add_argument("--glyph", type=int, default=351,
                        help="Episode II source cell index (default: 351)")
    parser.add_argument("--escape", type=lambda value: int(value, 16), default=0x1F,
                        metavar="XX", help="Episode I destination escape in hex (default: 1f)")
    args = parser.parse_args()
    if args.selftest:
        selftest()
        print("Both fonts passed the glyph and metrics checks and byte-exact round trips.")
    if args.transplant is not None:
        src, dst, out = args.transplant
        try:
            out.write_bytes(transplant(dst.read_bytes(), src.read_bytes(), args.glyph, args.escape))
        except (OSError, ValueError, IndexError) as exc:
            parser.error(str(exc))
    if args.chart is not None or args.cell is not None:
        if args.font is None:
            parser.error("--chart and --cell require a font path")
        if args.cell is not None and not 0 <= args.cell < 4096:
            parser.error("--cell must be between 0 and 4095")
        try:
            font = load_font(args.font)
            if args.chart is not None:
                render_chart(font, args.chart)
            if args.cell is not None:
                print("\n".join(_ascii_rows(font.cell(args.cell))))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    elif not args.selftest and args.transplant is None:
        parser.error("specify --chart, --cell, --selftest, or --transplant")


if __name__ == "__main__":
    _main()
