"""English text in the Episode I item, segment, casino and Xeno Card tables."""
from __future__ import annotations

import re
import struct
from collections import defaultdict
from dataclasses import dataclass

from . import text as T

EVT_ITEM = r"karakama\evtitem.dat"
MAPEX = r"endou\mapex.bin"
CASINO = r"tanaka\casino.res"
CARD = r"carddata\card.dat"
MAP_SLOT = 0x2000  # MenuMapExTextLoad, main/menu_1.c
CARD_SLOT = 0xC000  # CardDataLoad at 0x01000000, CardGraphicLoad at 0x0100C000
PATHS = {EVT_ITEM: "evtitem", MAPEX: "mapex", CASINO: "casino", CARD: "card"}


@dataclass(frozen=True)
class Field:
    key: int       # original field start (or, for card.dat, its pointer's address)
    raw: bytes
    box: str
    group: str
    max_bytes: int | None = None

    @property
    def kind(self):
        return "name" if self.box.endswith("_name") else "description"

    @property
    def font_bytes(self):
        return card_font_bytes(self.raw) if self.box in CARD_CONVERTED else self.raw


def _cstring(data: bytes, pos: int, end: int) -> bytes:
    if not 0 <= pos < end <= len(data):
        raise ValueError(f"text field outside table at {pos:#x}")
    return data[pos:data.index(b"\0", pos, end)]


# InitUwamonoSys / dataEvtItmNameGet: 255 fixed 128-byte records, two
# consecutive NUL strings (not two fixed fields). MenuItemInfoMain copies
# the description into its 128-byte buffer and draws it with eMessage.
def _event_items(data):
    if len(data) != 255 * 128:
        raise ValueError("unexpected evtitem.dat size")
    for i, start in enumerate(range(0, len(data), 128), 1):
        end = start + 128
        name = _cstring(data, start, end)
        desc_at = start + len(name) + 1
        desc = _cstring(data, desc_at, end)
        group = f"Key item {i}: {T.decode(name)}"
        yield (start, end), (
            Field(start, name, "key_item_name", group, 126 - len(desc)),
            Field(desc_at, desc, "key_item_desc", group, 126 - len(name)),
        )


# MenuSegment*Get: consecutive NUL strings in three fixed-start blocks.
# The two upper windows use eMessage. Descriptions share MenuItemInfoMain's
# 128-byte scratch buffer. The last unused name/description is preserved.
_MAP_BLOCKS = (
    (0, 0x3C0, 23, 22, "segment_desc"),
    (0x3C0, 0x540, 23, 22, "segment_name"),
    (0x540, None, 18, 18, "segment_location"),
)


def _map_blocks(data):
    for start, limit, count, used, box in _MAP_BLOCKS:
        pos = start
        fields = []
        for i in range(count):
            raw = _cstring(data, pos, len(data) if limit is None else limit)
            fields.append(Field(pos, raw, box, f"Segment {i + 1}",
                                127 if box == "segment_desc" else None))
            pos += len(raw) + 1
        yield start, limit, fields, used


# ov11/mini_g.c RES_Load and CasinoResourcePrefix: 51 prize records with
# name[40] and description[80]; four coin offers with description[28].
# The exchange draws these directly with xglFontPrint, not the message VM.
def _casino(data):
    if len(data) != 0x1D40:
        raise ValueError("unexpected CASINO.res size")
    for i in range(51):
        start = 8 + 0x7C * i + 4
        name = _cstring(data, start, start + 40)
        group = f"Prize {i + 1}: {T.decode(name)}"
        yield Field(start, name, "casino_name", group, 39)
        yield Field(start + 40, _cstring(data, start + 40, start + 120),
                    "casino_desc", group, 79)
    for i in range(4):
        start = 0x18BC + 0x20 * i + 4
        yield Field(start, _cstring(data, start, start + 28),
                    "casino_offer", f"Coin offer {i + 1}", 27)


# ov10/CardDataLoad: 16-byte header, 0x24-byte CardDefinitions, then NUL
# strings addressed by absolute u32 file offsets. Retail has a name and a
# caption per card; descriptionOffset is a fallback and is zero on this disc.
CARD_CONVERTED = {"card_name", "card_caption"}
_HASH = re.compile(rb"##|#[0-9a-fA-F]{2}")
_CARD_ESC = re.compile(rb"\\\\[\\%]|[@#$]|[\xd0-\xd3][\xa1-\xfe]")
_CARD_TO_FONT = {b"@": b",", b"#": b"'", b"$": b"\n",
                 bytes((92, 92, 92)): b"#73", bytes((92, 92, 37)): b"#23"}
_FONT_TO_CARD = {b",": b"@", b"'": b"#", b"\n": b"$"}


def _packed_glyph(code):
    return (code & 0xFFFF).to_bytes(2, "big")


_RAW_ESCAPES = {_packed_glyph(T.escape_code(n)): b"#%02x" % n for n in range(256)}
_RAW_ESCAPES.update({_packed_glyph(T.ASCII2EUC[c - 32]): bytes((c,)) for c in b"$@"})
_RAW_ESCAPES[_packed_glyph(T.ASCII2EUC[3])] = b"##"
_CARD_TO_FONT.update(_RAW_ESCAPES)


def card_font_bytes(raw: bytes) -> bytes:
    """Undo CardNameConvert/CardDispTxtSub's disk conventions for editing."""
    return _CARD_ESC.sub(lambda m: _CARD_TO_FONT.get(m[0], m[0]), raw)


def card_storage(raw: bytes) -> bytes:
    """Those converters reserve ASCII '#'. Pass font escapes as the equivalent
    two-byte xgl EUC glyph code instead. Style 0x19 0x03 draws it proportionally,
    and the in-place converter will not reinterpret it on later draws."""
    out = bytearray()
    i = 0
    while i < len(raw):
        b = raw[i:i + 1]
        if m := _HASH.match(raw, i):
            code = T.ASCII2EUC[3] if m[0] == b"##" else T.escape_code(int(m[0][1:], 16))
            out += _packed_glyph(code)
            i = m.end()
            continue
        if b in (b"$", b"@"):
            out += _packed_glyph(T.ASCII2EUC[b[0] - 32])
        elif b == b"#":
            raise ValueError("incomplete card font escape")
        elif b == b"\\" and i + 2 < len(raw) and raw[i+1:i+2] == b"\\" and raw[i+2] in b"\\%":
            # A literal backslash in this sequence would trigger the converter.
            out += _packed_glyph(T.ASCII2EUC[ord("\\") - 32])
        else:
            out += _FONT_TO_CARD.get(b, b)
        i += 1
    return bytes(out)


# Prefer the editable ASCII backslash when reading back escaped sequences.
_CARD_TO_FONT[_packed_glyph(T.ASCII2EUC[ord("\\") - 32])] = b"\\"


def _card_layout(data):
    if data[4:16] != b"CardData1.10":
        raise ValueError("unexpected card.dat header")
    count, = struct.unpack_from("<H", data)
    start = 16 + 0x24 * count
    for i in range(count):
        pos = 16 + i * 0x24 + 0x18
        name, caption, desc = struct.unpack_from("<III", data, pos)
        raws = []
        for offset in (name, caption, desc):
            if offset and offset < start:
                raise ValueError("card string pointer points into its header")
            raws.append(_cstring(data, offset, len(data)) if offset else b"")
        group = f"Card {i}: {T.decode(card_font_bytes(raws[0]))}"
        # Narrowest hand list copies 14 * 2 bytes into its name buffer.
        for j, (off, box, max_bytes) in enumerate(zip(
                (name, caption, desc), ("card_name", "card_caption", "card_desc"), (28, None, None))):
            if off:
                yield Field(pos + 4 * j, raws[j], box, group, max_bytes), off


def fields(path: str, data: bytes):
    key = path.lower()
    if key == EVT_ITEM:
        for _, record in _event_items(data):
            yield from record
    elif key == MAPEX:
        blocks = list(_map_blocks(data))
        names = blocks[1][2]
        for i in range(max(used for _, _, _, used in blocks)):
            for _, _, entries, used in blocks:
                if i >= used:
                    continue
                field = entries[i]
                yield Field(field.key, field.raw, field.box,
                            f"{field.group}: {T.decode(names[i].raw)}", field.max_bytes)
    elif key == CASINO:
        yield from _casino(data)
    elif key == CARD:
        for field, _ in _card_layout(data):
            yield field
    else:
        raise ValueError(f"unknown text table {path}")


def _insert(raw, values):
    result = b"\0".join(values) + b"\0"
    if len(result) > len(raw):
        raise ValueError(f"fields need {len(result)} bytes including NULs, slot holds {len(raw)}")
    return result.ljust(len(raw), b"\0")


def rebuild(path: str, data: bytes, replacements: dict[int, bytes]) -> bytes:
    if not replacements:
        return data
    new = {}
    for field in fields(path, data):
        raw = replacements.get(field.key)
        if raw is None or raw == field.font_bytes or T.decode(raw) == T.decode(field.font_bytes):
            continue
        if field.box in CARD_CONVERTED:
            raw = card_storage(raw)
        if b"\0" in raw:
            raise ValueError(f"{field.group}: text contains an embedded NUL")
        if field.max_bytes is not None and len(raw) > field.max_bytes:
            raise ValueError(f"{field.group}: text needs {len(raw)} bytes, limit is {field.max_bytes}")
        if raw != field.raw:
            new[field.key] = raw
    if not new:
        return data

    out = bytearray(data)
    key = path.lower()
    if key == EVT_ITEM:
        for (start, end), record in _event_items(data):
            if any(f.key in new for f in record):
                out[start:end] = _insert(data[start:end], [new.get(f.key, f.raw) for f in record])
    elif key == MAPEX:
        for start, limit, entries, _ in _map_blocks(data):
            if any(f.key in new for f in entries):
                values = [new.get(f.key, f.raw) for f in entries]
                if limit is None:
                    old_end = entries[-1].key + len(entries[-1].raw) + 1
                    tail = data[old_end:]
                    payload = b"\0".join(values) + b"\0"
                    if any(tail):
                        payload += tail
                    out[start:] = payload.ljust(len(data) - start, b"\0")
                    if len(out) > MAP_SLOT:
                        raise ValueError(f"mapex.bin exceeds the {MAP_SLOT}-byte load buffer")
                else:
                    out[start:limit] = _insert(data[start:limit], values)
    elif key == CASINO:
        for f in _casino(data):
            if f.key in new:
                # The retail padding can contain nonzero leftovers. Nothing
                # after the terminator is used, so leave unneeded bytes alone.
                value = new[f.key] + b"\0"
                out[f.key:f.key + len(value)] = value
    elif key == CARD:
        # Keep the header and all non-text bytes, reflow the NUL string
        # pool, and update every pointer. Preserve pointer aliases unless
        # their replacement differs and preserve any gaps/tail verbatim.
        pointers = defaultdict(list)
        for f, target in _card_layout(data):
            pointers[target].append(f)
        out = bytearray(data[:min(pointers)])
        cursor = min(pointers)
        for pos, items in sorted(pointers.items()):
            if pos < cursor:
                raise ValueError("overlapping card strings")
            out += data[cursor:pos]
            reloc = {}
            for f in items:
                raw = new.get(f.key, f.raw)
                if raw not in reloc:
                    reloc[raw] = len(out)
                    out += raw + b"\0"
                struct.pack_into("<I", out, f.key, reloc[raw])
            cursor = pos + len(items[0].raw) + 1
        out += data[cursor:]
        if len(out) > CARD_SLOT:
            raise ValueError(f"card.dat exceeds the {CARD_SLOT}-byte load buffer")
    return bytes(out)
