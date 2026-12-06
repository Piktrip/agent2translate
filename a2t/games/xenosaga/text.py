"""Xenosaga text: decoding the game's bytes into editable text, encoding a
translation back, and measuring it exactly like the engine does.

Byte level (documentation/formats/text-and-fonts.md):
  * ASCII is drawn through ascii2euc (proportional Latin glyphs).
  * "#xx" (two hex digits) selects glyph xx of the proportional block, "##" is "#".
  * EUC-JP pairs (bytes >= 0xA1) are full-width glyphs (20 px).
  * "/[name(args)]" are MIF2 message tags (label, waitkey, clear, close, ...).
Editable text (what translators see):
  * Unicode letters for the escapes (Ä Ö Ü ä ö ü é ...), "\n" for newlines.
  * Tags stay as written: /[label(Shion)], /[waitkey(64)], /[color(0xFF8080)].
  * Escapes without a known character stay as "#xx".
"""
from __future__ import annotations

import re
import struct

# ---- character map ---------------------------------------------------------

# Escape number -> character, from the glyph table in text-and-fonts.md
# ("The proportional block") and the ascii2euc table. Only entries that
# are certain are listed; unknown escapes stay "#xx" in the editable text.
_ROW0 = "ÆÀÂÄÁÅÃÇÉÊËÈÍÎÏÌÐÑŒÓÔÖÒÕØÚÛÜÙÝŸ"      # #00-#1E
_ROW1 = "æàâäáåãçéêëèﬁﬂíîïìñœóôöòõøúûüùýÿ"     # #20-#3F
ESCAPE_CHARS: dict[int, str] = {}
for _i, _c in enumerate(_ROW0):
    ESCAPE_CHARS[_i] = _c
for _i, _c in enumerate(_ROW1):
    ESCAPE_CHARS[0x20 + _i] = _c
ESCAPE_CHARS.update({
    0x41: "£", 0x43: "ƒ", 0x45: "¢", 0x46: "€", 0x47: "™", 0x48: "©", 0x49: "®",
    0x4B: "ª", 0x4C: "º", 0x4D: "†", 0x4E: "‡", 0x4F: "§", 0x50: "¶", 0x53: "¡",
    0x55: "¿", 0x5C: "‘", 0x5E: "“", 0x60: "‚", 0x61: "„", 0x62: "…", 0x63: "‥",
    0x66: "«", 0x67: "»", 0x80: "¸", 0x84: "‰", 0x86: "—", 0x8B: "○",
    0x8F: "Þ", 0x90: "þ", 0x91: "β", 0x93: "Š", 0x94: "š", 0x95: "±", 0x96: "¹",
    0x97: "²", 0x98: "³", 0x9D: "÷", 0xA0: "–", 0xA5: "ð", 0xA6: "µ", 0xA7: "¼",
    0xA8: "½", 0xA9: "¾", 0xAA: "¤", 0xAB: "¦",
})
CHAR_ESCAPES = {c: x for x, c in ESCAPE_CHARS.items()}
# Glyphs verified by rendering the fonts (fontimg.py, font1_chart.png).
# ASCII ' and " are already drawn as ’ and ” (ascii2euc -> #5D, #5F), so the
# curly closing marks are written as plain ASCII. The em dash #86 has no
# metrics (drawn 5 px wide), so it falls back to the en dash.
ASCII_ALIASES = {"’": "'", "”": '"', "—": "–"}

# EUC characters that appear in English text and that translators may keep.
# Besides these, every symbol of EUC rows 0xA1-0xA2 and 0xA6-0xA8 (punctuation,
# shapes, arrows, Greek, Cyrillic, box drawing) and the full-width digits and
# letters of row 0xA3 are accepted: the kanji font has them all (U.M.N. pages
# use ■, frames and full-width digits). Kana and kanji are refused, they would
# only appear by mistake in a Latin-script translation.
EUC_ALLOWED = {"・", "○", "×", "△", "□", "◆", "▼", "★", "※", "←", "→", "―"}
EUC_ALLOWED_ROWS = {0xA1, 0xA2, 0xA3, 0xA6, 0xA7, 0xA8}
_EVT_EUC_TOKEN = rb"[\x00-\x7f]|[\xa1-\xa3][\xa1-\xfe]"

TAG_RE = re.compile(r"/\[[^\]]*\]")
# Control code blocks in editable text: "{0C808080}" = code 0x0C and its operands.
CTRL_RE = re.compile(r"\{((?:[0-9A-Fa-f]{2})+)\}")

# Operand bytes of the font control codes 0x00-0x1F (spcode_0 in
# src/main/xgl_font.c, text-and-fonts.md "Font control codes"); 0x08 and 0x15
# are computed in ctrl_len. 0x1E (icon in eMessage text) takes one operand.
_SPCODE = [0, 1, 1, 1, 1, 1, 3, 0, None, 0, 0, 0, 3, 1, 5, 3,
           5, 6, 2, 2, 0, None, 0, 7, 1, 1, 0, 1, 0, 0, 1, 0]


def ctrl_len(raw: bytes, i: int) -> int:
    """Bytes of the control code at raw[i] including its operands."""
    c = raw[i]
    if c == 0x08:
        fl = raw[i + 1] if i + 1 < len(raw) else 0
        n = 1 + 2 * bool(fl & 1) + 2 * bool(fl & 2) + 3 * bool(fl & 4) + \
            2 * bool(fl & 8) + 2 * bool(fl & 0x10)
    elif c == 0x15:
        n = 1 + (raw[i + 1] if i + 1 < len(raw) else 0)
    else:
        n = _SPCODE[c]
    return min(1 + n, len(raw) - i)


def ctrl_codes(text: str) -> list[str]:
    """The control code blocks of an editable text, in order (upper case)."""
    return [m.group(1).upper() for m in CTRL_RE.finditer(text)]
TAG_PART_RE = re.compile(r"\s*([A-Za-z_$#][\w$#]*)\s*(?:\(([^)]*)\))?\s*")


def decode(raw: bytes) -> str:
    """Game bytes (without the trailing NUL) -> editable text."""
    out = []
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 0x23 and i + 1 < n:          # '#'
            if raw[i + 1] == 0x23:
                out.append("#")
                i += 2
                continue
            h = raw[i + 1:i + 3]
            if len(h) == 2 and all(chr(c) in "0123456789abcdefABCDEF" for c in h):
                x = int(h, 16)
                c = ESCAPE_CHARS.get(x)
                out.append(c if c else "#" + h.decode().lower())
                i += 3
                continue
            out.append("#")
            i += 1
        elif b >= 0xA1 and i + 1 < n:
            try:
                out.append(raw[i:i + 2].decode("euc_jp"))
            except UnicodeDecodeError:
                out.append("{%02X%02X}" % (b, raw[i + 1]))
            i += 2
        elif b < 0x20 and b not in (0x0A, 0x09):
            k = ctrl_len(raw, i)
            out.append("{" + raw[i:i + k].hex().upper() + "}")
            i += k
        else:
            out.append(chr(b))
            i += 1
    return "".join(out)


class EncodeError(ValueError):
    pass


def encode(text: str, substitutions: dict[str, str] | None = None, *, euc=()) -> bytes:
    """Editable text -> game bytes (no NUL). Raises EncodeError listing the
    characters the font cannot draw."""
    subs = substitutions or {}
    out = bytearray()
    bad = []
    i = 0
    while i < len(text):
        c = text[i]
        if c in euc:
            out += c.encode("euc_jp")
            i += 1
            continue
        c = ASCII_ALIASES.get(c, c)
        if c in subs:
            out += encode(subs[c])
            i += 1
            continue
        m = CTRL_RE.match(text, i)
        if m:
            out += bytes.fromhex(m.group(1))
            i = m.end()
            continue
        if c == "#":
            if re.match(r"#[0-9a-fA-F]{2}", text[i:i + 3]):
                out += text[i:i + 3].encode()
                i += 3
            else:
                out += b"##"
                i += 1
            continue
        o = ord(c)
        if 0x20 <= o < 0x7F or c in "\n\t":
            out.append(o)
        elif c in EUC_ALLOWED:              # ○ × △ ...: the 2-byte EUC form, as the game writes them
            out += c.encode("euc_jp")
        elif c in CHAR_ESCAPES:
            out += b"#%02x" % CHAR_ESCAPES[c]
        else:
            try:
                e = c.encode("euc_jp")
                if len(e) == 2 and (c in EUC_ALLOWED or e[0] in EUC_ALLOWED_ROWS):
                    out += e
                else:
                    bad.append(c)
            except UnicodeEncodeError:
                bad.append(c)
        i += 1
    if bad:
        raise EncodeError("characters the font cannot draw: " + " ".join(sorted(set(bad))))
    return bytes(out)


def tags(text: str) -> list[tuple[str, str]]:
    """The MIF2 tags of a text as (name, args) in order."""
    res = []
    for t in TAG_RE.findall(text):
        for part in t[2:-1].split(";"):
            m = TAG_PART_RE.fullmatch(part)
            if m:
                res.append((m.group(1), (m.group(2) or "").strip()))
            else:
                res.append((part.strip(), ""))
    return res


def strip_tags(text: str) -> str:
    return TAG_RE.sub("", text)


def has_only_evt_euc(raw: bytes) -> bool:
    """Validate consecutive ASCII bytes and complete EUC symbol/Latin pairs."""
    return re.fullmatch(rb"(?:" + _EVT_EUC_TOKEN + rb")*", raw) is not None


def euc_preferences(raw: bytes) -> str:
    """These displayed characters are ambiguous with ASCII/#xx. Remember
    the source's full-width form without changing the general escape map."""
    if raw.isascii():
        return ""
    choices = set()
    for m in re.finditer(_EVT_EUC_TOKEN, raw):
        pair = m[0]
        if len(pair) == 2:
            c = decode(pair)
            if len(c) == 1 and encode(c) != pair:
                choices.add(c)
    return "".join(sorted(choices))


# ---- measuring ---------------------------------------------------------------

ASCII2EUC = [41377, 53685, 53698, 53733, 53929, 53734, 53928, 53696, 53707, 53708, 53684,
             53758, 53690, 53757, 53689, 53716, 41904, 41905, 41906, 41907, 41908, 41909,
             41910, 41911, 41912, 41913, 53692, 53691, 53703, 53756, 53704, 53687, 53677,
             41921, 41922, 41923, 41924, 41925, 41926, 41927, 41928, 41929, 41930, 41931,
             41932, 41933, 41934, 41935, 41936, 41937, 41938, 41939, 41940, 41941, 41942,
             41943, 41944, 41945, 41946, 53709, 53669, 53710, 53720, 53715, 53722, 41953,
             41954, 41955, 41956, 41957, 41958, 41959, 41960, 41961, 41962, 41963, 41964,
             41965, 41966, 41967, 41968, 41969, 41970, 41971, 41972, 41973, 41974, 41975,
             41976, 41977, 41978, 53711, 53713, 53712, 53736, 41377]
_TBL7 = (-16, 10, 37)


def escape_code(n: int) -> int:
    """xglFontAscii2Euc's two-byte glyph code for a #xx escape."""
    v = n + 32
    return ((v // 94 << 8) + v % 94 - 0x2F5F) & 0xFFFF


def check_proportional(row: int, col: int) -> int:
    """xglFontCheckProportional: EUC code -> proportional slot or -1."""
    if row == 0xA7:
        return {0xA3: 0x41, 0xA1: 0x40, 0xA6: 0x42}.get(col, -1)
    if row == 0xA1:
        if col == 0xA1:
            return 0x25
        if col == 0xA5:
            return 0x0A
    if row == 0xA3:
        return _TBL7[((col - 0xA0) >> 5) % 3] + (col & 0x1F)
    if row >= 0xD0:
        glyph = (col + row * 94 - 0x4D21) & 0xFFFF
        r = ~(glyph >> 5) & 7
        if r < 2:
            r ^= 1
        return (r << 5) + (glyph & 0x1F)
    return -1


class Font:
    """Proportional metrics of font0.tex / font1.tex."""

    def __init__(self, data: bytes):
        self.metrics = [struct.unpack_from("BB", data, 0x78040 + 2 * s) for s in range(256)]
        self.default_width = 4

    def slot_width(self, slot: int, *, default_width: int | None = None) -> int:
        left, right = self.metrics[slot]
        if left == 0:                       # no metrics: default width box
            return (self.default_width if default_width is None else default_width) + 1
        return right - left + 3

    def code_width(self, hi: int, lo: int, proportional: bool = True, *,
                   default_width: int | None = None) -> int:
        slot = check_proportional(hi, lo)
        if proportional and slot >= 0:
            return self.slot_width(slot, default_width=default_width)
        return 20


def units(raw: bytes, *, evt_tags: bool = True):
    """Splits game bytes into display units: ('char', hi, lo, nbytes),
    ('nl',), ('space', hi, lo), ('tag', bytes), ('ctrl', bytes)."""
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if evt_tags and b == 0x2F and i + 1 < n and raw[i + 1] == 0x5B:  # "/["
            j = raw.find(b"]", i)
            j = n - 1 if j < 0 else j
            yield ("tag", raw[i:j + 1])
            i = j + 1
        elif b == 0x0A:
            yield ("nl",)
            i += 1
        elif b < 0x20:
            k = ctrl_len(raw, i)
            yield ("ctrl", raw[i:i + k])
            i += k
        elif b < 0xA0:
            start = i
            if b == 0x23 and i + 1 < n:
                if raw[i + 1] == 0x23:
                    code = ASCII2EUC[3]
                    i += 2
                else:
                    try:
                        hi_ = int(chr(raw[i + 1]), 16)
                        lo_ = int(chr(raw[i + 2]), 16) if i + 2 < n else 0
                    except ValueError:
                        hi_, lo_ = 0, 0
                    code = escape_code(hi_ * 16 + lo_)
                    i += 3
                yield ("char", code >> 8, code & 0xFF, 1, raw[start:i])
            else:
                code = ASCII2EUC[b - 0x20] if b < 0x80 else 0xA1A1
                kind = "space" if b == 0x20 else "char"
                yield (kind, code >> 8, code & 0xFF, 1, raw[i:i + 1])
                i += 1
        else:
            lo = raw[i + 1] if i + 1 < n else 0
            yield ("char", b, lo, 2, raw[i:i + 2])
            i += 2


def unit_width(font: Font, u, proportional_euc: bool = False) -> int:
    if u[0] in ("char", "space"):
        hi, lo = u[1], u[2]
        # ASCII-derived glyphs are always proportional in MSG_queuePop.
        return font.code_width(hi, lo, proportional=(u[3] == 1 or proportional_euc))
    return 0


def _proportional(u, current: bool) -> bool:
    if u[0] == "ctrl" and len(u[1]) == 2 and u[1][0] == 0x19:
        return bool(u[1][1])
    return current


def word_width(font: Font, us, k: int, proportional_euc: bool = False) -> int:
    """xglFontGetStringWidth2(text, 2) from unit k: up to the next space,
    '/' or newline (the first unit always counts)."""
    w = 0
    first = True
    for u in us[k:]:
        if u[0] == "nl" or (not first and u[0] == "space"):
            break
        if u[0] == "tag":
            if not first:
                break
            continue
        proportional_euc = _proportional(u, proportional_euc)
        w += unit_width(font, u, proportional_euc)
        first = False
    return w


def layout(raw: bytes, font: Font, limit: int, line_bytes: int = 0xC0):
    """Simulates MSG_queuePop line breaking. Returns a list of lines
    (width, raw_bytes, forced, buffer_bytes): forced marks a line broken inside
    a word because the word alone was too wide; buffer_bytes is what the line
    takes in the window's line buffer (2 per glyph)."""
    us = [u for u in units(raw) if u[0] != "tag"]
    lines = []
    width = 0
    cur = bytearray()
    nb = 0
    k = 0
    started = False
    proportional = False
    while k < len(us):
        u = us[k]
        if u[0] == "nl":
            lines.append((width, bytes(cur), False, nb))
            width, cur, started, nb = 0, bytearray(), False, 0
            k += 1
            continue
        if u[0] == "ctrl":
            proportional = _proportional(u, proportional)
            k += 1
            continue
        if u[0] == "space":
            if started and width == 0 and not (k + 1 < len(us) and us[k + 1][0] == "space"):
                k += 1                      # a line does not start with a space
                continue
            if width + word_width(font, us, k + 1, proportional) >= limit:
                lines.append((width, bytes(cur), False, nb))
                width, cur, nb = 0, bytearray(), 0
                k += 1
                continue
        w = unit_width(font, u, proportional)
        width += w
        cur += u[4]
        nb += 2
        started = True
        k += 1
        if width >= limit and k < len(us) and us[k][0] not in ("nl", "space"):
            lines.append((width, bytes(cur), True, nb))
            width, cur, nb = 0, bytearray(), 0
    if cur or not lines:
        lines.append((width, bytes(cur), False, nb))
    return lines


def measure(raw: bytes, font: Font) -> list[int]:
    """Pixel width of each manual line (split at newline), no wrapping."""
    res = []
    w = 0
    proportional = False
    for u in units(raw):
        if u[0] == "nl":
            res.append(w)
            w = 0
        else:
            proportional = _proportional(u, proportional)
            w += unit_width(font, u, proportional)
    res.append(w)
    return res


def display_pages(raw: bytes, font: Font, wrap: int | None, *, emessage: bool):
    """Measure direct xglFontPrint / eMessage text, including its icons.

    eMessage scans for wraps using proportional widths (and skipping icons)
    before drawing with the active style. For the direct font path, wrap is
    only used when the caller sets it. No evt markup is interpreted here.
    """
    page = bytearray()
    lines = []
    line = []
    proportional = True
    scan_width = 0

    def flush(parts):
        lines.append((sum(x[1] for x in parts), b"".join(x[0] for x in parts)))

    for u in units(raw, evt_tags=False):
        kind = u[0]
        if kind == "ctrl" and u[1] == b"\x1f" and emessage:
            flush(line)
            yield bytes(page), lines
            page, lines, line, scan_width = bytearray(), [], [], 0
            continue
        if kind == "nl":
            page.append(10)
            flush(line)
            line, scan_width = [], 0
            continue
        if kind == "ctrl":
            part = u[1]
            if len(part) == 2 and part[0] == 0x19:
                proportional = bool(part[1] & 1)
            width = 20 if emessage and part[0] == 0x1e else 0
            scan = 0
        else:
            part = u[4]
            width = font.code_width(u[1], u[2], proportional) if proportional else (
                16 if u[3] == 1 else 20)
            scan = (4 if kind == "space" else unit_width(font, u, True)) if emessage else width
        page += part
        line.append((part, width, scan, kind == "space"))
        scan_width += scan
        if wrap and scan_width > wrap:
            at = next((i for i in range(len(line) - 1, 0, -1) if line[i][3]), None)
            if at is not None:
                flush(line[:at])
                line = line[at + 1:]
                scan_width = sum(x[2] for x in line)
    if page or line or not raw:
        flush(line)
        yield bytes(page), lines
