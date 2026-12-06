"""Lossless byte-level readers and writers for Episode I's U.M.N. text."""

from __future__ import annotations

import re
import struct
from collections import Counter
from dataclasses import dataclass, field


_HEADER_SIZE = 0x60
_PICTURE_TABLE = 0x20
_PICTURE_ENTRY = struct.Struct("<IHH")
_PICTURE_SLOTS = 8

# src/ov02/tsk_umn_mail_pas.c, tskUmnMailDisp: the open mail/reply
# window is 480 px, but cursor_x (TyaUmlDispParam.render_width) is width - 6.
# Keywords have 480 px (tskUmnDataBaseKeyWord in umn_guno_data_base_get.c).
# Use the smaller of the two scissors in tyaUmlDispType3Sub0. No auto-wrap:
# tyaUmlType3FontText in src/ov02/tya_uml.c sets the font wrap width to zero.
PAGE_TEXT_WIDTH: int = 474
# 15 02 04 01/07 selects fixed boxes for proportional glyphs. Full-width
# EUC glyphs still take two boxes (src/main/xgl_font.c, xglFontGetProportionalSize).
PAGE_FIXED_COLUMNS: int = PAGE_TEXT_WIDTH // 10
# src/main/e_message.c, eMessageSet and eMessageDrawType01: half-width 240,
# doubled to 480. Wrap positions are checked at spaces, not at every glyph.
EVENT_WIDTH: int = 480
# Visual budget, not enforced by eMessage: tskUmnManzaiWin in
# src/ov02/umn_procurator.c uses an 80 px ribbon, text at y + 4 and 24 px pitch.
EVENT_LINES: int = 3
# Upper bound for plain, picture-free text in tyaUmlDispLoad (tya_uml.c):
# 1 MiB less the header and the 8-byte tail callback plus NUL. Not a safe
# per-page budget: sector-rounded input, decoded pictures and @ expansion
# share the arena, and xglFontPrint queues the expanded text in xgl_font.c's
# shared 0x2860-byte font queue, including other draws and record headers.
UML_MAX_TEXT: int = 0x100000 - _HEADER_SIZE - 9

# src/main/xgl_font.c, spcode_0 and xglFontGetSPcodeSize (operand counts).
_OPERANDS = (0, 1, 1, 1, 1, 1, 3, 0, 0, 0, 0, 0, 3, 1, 5, 3,
             5, 6, 2, 2, 0, 0, 0, 7, 1, 1, 0, 1, 0, 0, 0, 0)
_POSITION_OPERANDS = (2, 2, 3, 2, 2)


def _unit_end(data: bytes, pos: int, limit: int, *, event: bool = False) -> int:
    code = data[pos]
    if code in (8, 0x15):
        if pos + 1 >= limit:
            raise ValueError(f"missing operand for font code {code:#04x} at {pos:#x}")
        operand = data[pos + 1]
        count = (sum(n for bit, n in enumerate(_POSITION_OPERANDS) if operand & (1 << bit))
                 if code == 8 else operand)
        end = pos + 2 + count
    elif event and code == 0x1E:
        end = pos + 2  # eMessage's icon number is not part of spcode_0.
    else:
        end = pos + 1 + (_OPERANDS[code] if code < 0x20 else 0)
    if end > limit:
        raise ValueError(f"truncated font code {code:#04x} at {pos:#x}")
    return end


def _nul_end(data: bytes, start: int, limit: int) -> int:
    pos = start
    while pos < limit and data[pos] != 0:
        pos = _unit_end(data, pos, limit)
    if pos == limit:
        raise ValueError(f"missing text terminator after {start:#x}")
    return pos


def _lines(raw: bytes):
    """Yield (line, newline) without treating an operand of value 10 as LF."""
    start = pos = 0
    while pos < len(raw):
        if raw[pos] == 0x0A:
            yield raw[start:pos], b"\n"
            start = pos + 1
        pos = _unit_end(raw, pos, len(raw))
    yield raw[start:], b""


def _validate_text(raw: bytes) -> None:
    pos = 0
    while pos < len(raw):
        if raw[pos] == 0:
            raise ValueError(f"embedded text terminator at {pos:#x}")
        pos = _unit_end(raw, pos, len(raw))


def _jpeg_end(data: bytes, start: int, limit: int) -> int:
    """Find EOI, skipping marker payloads and stuffed entropy bytes."""
    if data[start:start + 2] != b"\xff\xd8":
        raise ValueError(f"missing JPEG SOI at {start:#x}")
    pos = start + 2
    scanning = False
    while pos < limit:
        if scanning:
            pos = data.find(b"\xff", pos, limit)
            if pos < 0:
                break
        elif data[pos] != 0xFF:
            raise ValueError(f"expected JPEG marker at {pos:#x}")
        while pos < limit and data[pos] == 0xFF:
            pos += 1
        if pos == limit:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            return pos
        if scanning and (marker == 0 or 0xD0 <= marker <= 0xD7):
            continue
        if marker == 1:  # standalone TEM marker
            continue
        if marker == 0 or 0xD0 <= marker <= 0xD8 or pos + 2 > limit:
            raise ValueError(f"invalid JPEG marker at {pos - 1:#x}")
        size = int.from_bytes(data[pos:pos + 2], "big")
        if size < 2 or pos + size > limit:
            raise ValueError(f"invalid JPEG segment size at {pos:#x}")
        pos += size
        scanning = marker == 0xDA  # SOS enters entropy-coded data.
    raise ValueError(f"missing JPEG EOI at or after {start:#x}")


@dataclass
class UmlPage:
    header: bytes
    text: bytes
    pictures: list[tuple[int, int, int, bytes]]  # (slot, x, y, JPEG)
    _text_padding: bytes = field(default=b"", repr=False)
    _picture_padding: dict[int, bytes] = field(default_factory=dict, repr=False)
    _file_size: int | None = field(default=None, repr=False)


def _picture_offset(header: bytes, slot: int) -> int:
    return struct.unpack_from("<I", header, _PICTURE_TABLE + _PICTURE_ENTRY.size * slot)[0]


def parse_uml(data: bytes) -> UmlPage:
    """Read the header, unexpanded text and JPEGs (in table slot order)."""
    if len(data) < _HEADER_SIZE or not data.startswith(b"UML\0"):
        raise ValueError("invalid UML page header")
    entries = []
    for slot in range(_PICTURE_SLOTS):
        offset, x, y = _PICTURE_ENTRY.unpack_from(data, _PICTURE_TABLE + slot * _PICTURE_ENTRY.size)
        if offset:
            if not _HEADER_SIZE < offset < len(data) or offset % 16:
                raise ValueError(f"invalid UML JPEG offset {offset:#x} in slot {slot}")
            entries.append((offset, slot, x, y))
    entries.sort()  # File order need not match slot order.
    first_picture = entries[0][0] if entries else len(data)
    end = _nul_end(data, _HEADER_SIZE, first_picture)
    pictures = []
    padding = {}
    for i, (offset, slot, x, y) in enumerate(entries):
        boundary = entries[i + 1][0] if i + 1 < len(entries) else len(data)
        jpeg_end = _jpeg_end(data, offset, boundary)
        pictures.append((slot, x, y, data[offset:jpeg_end]))
        padding[slot] = data[jpeg_end:boundary]
    return UmlPage(data[:_HEADER_SIZE], data[_HEADER_SIZE:end], sorted(pictures),
                   data[end + 1:first_picture], padding, len(data))


def _pad_picture(out: bytearray, original: bytes) -> None:
    # Keep any extra alignment blocks, and keep nonzero data in the gap even
    # if it now needs more padding. 0079 has an authoring remnant in one gap.
    content = original.rstrip(b"\0")
    size = (len(original) & -16) + (-len(out) % 16)
    if len(content) > size:
        size += (len(content) - size + 15) & -16
    out.extend(content.ljust(size, b"\0"))


def build_uml(page: UmlPage, text: bytes | None = None) -> bytes:
    """Serialize a page, relocating its 16-byte-aligned JPEGs if needed."""
    if len(page.header) != _HEADER_SIZE or not page.header.startswith(b"UML\0"):
        raise ValueError("invalid UML page header")
    raw = page.text if text is None else text
    _validate_text(raw)
    out = bytearray(page.header + raw + b"\0")
    for slot in range(_PICTURE_SLOTS):
        struct.pack_into("<I", out, _PICTURE_TABLE + slot * _PICTURE_ENTRY.size, 0)
    slots = [slot for slot, _, _, _ in page.pictures]
    if len(slots) != len(set(slots)) or any(not 0 <= slot < _PICTURE_SLOTS for slot in slots):
        raise ValueError("invalid or duplicate UML picture slot")
    if not slots and page._file_size is not None:
        # Picture-free dummies reserve a larger zero-padded block.
        if len(out) + len(page._text_padding) == page._file_size:
            out.extend(page._text_padding)
        else:
            content = page._text_padding.rstrip(b"\0")
            size = max(page._file_size, (len(out) + len(content) + 15) & -16)
            out.extend(content.ljust(size - len(out), b"\0"))
        return bytes(out)
    gap = page._text_padding
    pictures = sorted(page.pictures, key=lambda p: (_picture_offset(page.header, p[0]), p[0]))
    for slot, x, y, jpeg in pictures:
        _pad_picture(out, gap)
        _PICTURE_ENTRY.pack_into(out, _PICTURE_TABLE + slot * _PICTURE_ENTRY.size, len(out), x, y)
        out.extend(jpeg)
        gap = page._picture_padding.get(slot, b"")
    if pictures and pictures[-1][0] in page._picture_padding:
        out.extend(gap)  # Final padding is opaque and moves with the last JPEG.
    else:
        _pad_picture(out, gap)
    return bytes(out)


@dataclass
class Piece:
    kind: str
    raw: bytes


_MAIL_PREFIXES = (b"Subject: ", b"Sender: ")
_AT_MARKERS = frozenset((b"@*", b"@(", b"@)", b"@<", b"@>"))
_RULE = re.compile(rb"(?:[ \t]|\xa1[\xa1\xbd]|\xa8[\xa1-\xc0])*\Z")


def _separator(line: bytes) -> bool:
    """Blank lines, scroll marks, and rules with no words to translate."""
    visible = bytearray()
    pos = 0
    while pos < len(line):
        end = _unit_end(line, pos, len(line))
        if line[pos:pos + 2] in _AT_MARKERS:
            end = pos + 2
        elif line[pos] >= 0x20:
            visible.extend(line[pos:end])
        pos = end
    return bool(_RULE.fullmatch(visible) or re.fullmatch(rb"[ \t]*[-=_]{2,}[ \t]*", visible))


def _title_span(line: bytes) -> tuple[int, int] | None:
    start = None
    pos = 0
    while pos < len(line):
        end = _unit_end(line, pos, len(line))
        command = line[pos:end]
        if start is None and command == b"\r\x02":
            start = end
        elif start is not None and command == b"\r\x00":
            return start, pos
        pos = end
    return None


def split_uml_text(text: bytes, is_mail: bool) -> list[Piece]:
    """Separate the mail fields or keyword title, prose and literal separators."""
    pieces: list[Piece] = []

    def add(kind: str, raw: bytes) -> None:
        if kind in ("body", "fixed"):
            if not raw:
                return
            if pieces and pieces[-1].kind == kind:
                pieces[-1].raw += raw
                return
        pieces.append(Piece(kind, raw))

    pending = b""
    for i, (line, newline) in enumerate(_lines(text)):
        if is_mail and i < 2 and line.lstrip(b" ").startswith(_MAIL_PREFIXES[i]):
            prefix_end = len(line) - len(line.lstrip(b" ")) + len(_MAIL_PREFIXES[i])
            add("fixed", pending + line[:prefix_end])
            add(("subject", "sender")[i], line[prefix_end:])
            add("fixed", newline)
        elif not is_mail and i == 0 and (span := _title_span(line)) is not None:
            start, end = span
            add("fixed", line[:start])
            add("title", line[start:end])
            add("fixed", line[end:] + newline)
        elif _separator(line):
            add("fixed", pending + line + newline)
        else:
            add("body", pending + line)
            pending = newline
            continue
        pending = b""
    add("fixed", pending)
    return pieces


class _HeaderRecords(list):
    """Records plus the bytes from the end marker to EOF."""

    def __init__(self, records=(), tail: bytes = b"\0" * 4):
        super().__init__(records)
        self.tail = tail


def parse_header_list(data: bytes) -> list[dict]:
    """Read list entries in disk order, retaining the per-entry padding."""
    records = _HeaderRecords()
    pos = 0
    while pos + 4 <= len(data):
        size = struct.unpack_from("<I", data, pos)[0]
        if size == 0:
            records.tail = data[pos:]
            return records
        end = pos + 4 + size
        header_pos = pos + 8
        line_pos = header_pos + _HEADER_SIZE
        if line_pos + 2 > end or end > len(data):
            raise ValueError(f"invalid header list record size at {pos:#x}")
        first_end = _nul_end(data, line_pos, end)
        second_end = _nul_end(data, first_end + 1, end)
        records.append(dict(id=struct.unpack_from("<i", data, pos + 4)[0],
                            header=data[header_pos:line_pos], line1=data[line_pos:first_end],
                            line2=data[first_end + 1:second_end], padding=data[second_end + 1:end]))
        pos = end
    raise ValueError("missing header list end marker")


def build_header_list(records: list[dict]) -> bytes:
    """Serialize headers and lines, preserving their padding when unchanged."""
    out = bytearray()
    for record in records:
        header = record["header"]
        if len(header) != _HEADER_SIZE:
            raise ValueError("invalid UML header copy size")
        first, second = record["line1"], record["line2"]
        _validate_text(first)
        _validate_text(second)
        body = header + first + b"\0" + second + b"\0"
        default_padding = bytes(-len(body) % 4)
        padding = record.get("padding", default_padding)
        if (len(body) + len(padding)) % 4:
            padding = padding[:len(default_padding)].ljust(len(default_padding), b"\0")
        out.extend(struct.pack("<Ii", 4 + len(body) + len(padding), record["id"]))
        out.extend(body)
        out.extend(padding)
    out.extend(getattr(records, "tail", b"\0" * 4))
    return bytes(out)


def sync_header_list(records: list[dict], pages: dict[int, bytes]) -> list[dict]:
    """Return updated copies of the records for the supplied UML page IDs."""
    updated = _HeaderRecords(tail=getattr(records, "tail", b"\0" * 4))
    for old in records:
        record = old.copy()
        page_id = record["id"]
        if page_id in pages:
            page = parse_uml(pages[page_id])
            lines = _lines(page.text)
            (first, newline) = next(lines)
            if not newline:
                raise ValueError(f"UML page {page_id:04d} has fewer than two lines")
            second, _ = next(lines)
            if page_id < 9000:
                # UmnMailHeaderCreate uses these literal skips, not a prefix
                # search. The extra two spaces on 0013/0014 thus count too.
                for line, skip, kind in ((first, 9, "subject"), (second, 8, "sender")):
                    if not 0 <= len(line) - skip < 64:
                        raise ValueError(f"mail {page_id:04d} {kind} does not fit its 64-byte field")
            if (first, second) != (old["line1"], old["line2"]):
                length = len(first) + len(second) + 2
                pad_size = -length % 4
                old_padding = old.get("padding", b"")
                record["padding"] = old_padding[:pad_size].ljust(pad_size, b"\0")
            record.update(header=page.header, line1=first, line2=second)
        updated.append(record)
    return updated


@dataclass
class EventMsg:
    index: int
    speaker: str
    raw: bytes
    memo: bool
    span: tuple[int, int]


_EVENT_TAG = re.compile(rb"</?speech>|<char>|<msg>|</?memo>")
_OCTAL = re.compile(rb"\\([0-7]*)(\n*)")


def _event_text(escaped: bytes) -> bytes:
    # UmnEventTextGyouJump removes leading source LF and source LF after an
    # escaped wait-key. A literal LF elsewhere is part of the decoded text.
    def unescape(match: re.Match[bytes]) -> bytes:
        value = int(match[1] or b"0", 8) & 0xFF
        return bytes((value,)) + (b"" if value == 0x1F else match[2])

    return _OCTAL.sub(unescape, escaped.lstrip(b"\n"))


def parse_event(data: bytes) -> list[EventMsg]:
    """Read all messages, including memo messages, in source order."""
    messages = []
    pos = depth = 0
    speaker = ""
    while (match := _EVENT_TAG.search(data, pos)) is not None:
        tag = match[0]
        pos = match.end()
        if tag in (b"<speech>", b"</speech>"):
            speaker = ""
        elif tag == b"<memo>":
            depth += 1
        elif tag == b"</memo>":
            depth -= 1
        elif tag == b"<char>":
            for name in (b"UKUN", b"SHION"):
                if data.startswith(name, pos):
                    speaker = name.decode("ascii")
                    break
        elif tag == b"<msg>":
            end = data.find(b"<", pos)
            if end < 0 or not data.startswith(b"</msg>", end):
                raise ValueError(f"expected </msg> after {pos:#x}")
            messages.append(EventMsg(len(messages), speaker, _event_text(data[pos:end]),
                                     depth > 0, (pos, end)))
            pos = end + len(b"</msg>")
    return messages


def _escape_event(raw: bytes, original: bytes, defaults: dict[int, bytes]) -> bytes:
    escapes = defaults.copy()
    waits = []
    for match in _OCTAL.finditer(original):
        value = int(match[1] or b"0", 8) & 0xFF
        if match[1]:
            escapes[value] = b"\\" + match[1]
        if value == 0x1F:
            waits.append(match[2])
    prefix = original[:len(original) - len(original.lstrip(b"\n"))]
    out = bytearray(prefix)
    wait_index = 0
    needs_digit_separator = False
    operand_end = 0
    for i, byte in enumerate(raw):
        in_operand = i < operand_end
        if not in_operand and 0 < byte < 0x20:
            operand_end = _unit_end(raw, i, len(raw), event=True)
        # Escape whole control commands, including printable operands such
        # as 0x40 in the original colour commands (\14\200\100\100).
        escape = (in_operand or (byte < 0x20 and byte != 0x0A) or byte in b"<\\" or
                  (byte == 0x0A and (i == 0 or raw[i - 1] == 0x1F)) or
                  (needs_digit_separator and byte in b"01234567"))
        if escape:
            out.extend(escapes.get(byte, b"\\%o" % byte))
        else:
            out.append(byte)
        needs_digit_separator = escape
        if byte == 0x1F and not in_operand:
            # Preserve the source's separator after page ends. If a translation
            # adds pages, reuse the last observed separator for the extras.
            padding = waits[min(wait_index, len(waits) - 1)] if waits else prefix[:1]
            out.extend(padding)
            needs_digit_separator = not padding
            wait_index += 1
    return bytes(out)


def build_event(data: bytes, new: dict[int, bytes]) -> bytes:
    """Replace active messages without touching the rest of the script."""
    if not new:
        return data
    messages = parse_event(data)
    if any(not 0 <= index < len(messages) for index in new):
        raise ValueError("unknown event message index")
    style: dict[int, bytes] = {}
    for match in _OCTAL.finditer(data):
        if match[1]:
            style.setdefault(int(match[1], 8) & 0xFF, b"\\" + match[1])
    out = bytearray()
    pos = 0
    for msg in messages:
        if msg.index not in new or new[msg.index] == msg.raw:
            continue
        if msg.memo:
            raise ValueError(f"event message {msg.index} is inside a memo")
        start, end = msg.span
        out.extend(data[pos:start])
        out.extend(_escape_event(new[msg.index], data[start:end], style))
        pos = end
    out.extend(data[pos:])
    return bytes(out)


_PLUGIN_FIELDS = (32, 96)
_PLUGIN_SIZE = sum(_PLUGIN_FIELDS)


def parse_plugins(data: bytes) -> list[tuple[bytes, bytes]]:
    """Read the NUL-terminated name and description in each Plug-in record."""
    if len(data) % _PLUGIN_SIZE:
        raise ValueError("partial Plug-in record")
    records = []
    for pos in range(0, len(data), _PLUGIN_SIZE):
        begin = pos + _PLUGIN_FIELDS[0]
        name, sep1, _ = data[pos:begin].partition(b"\0")
        desc, sep2, _ = data[begin:pos + _PLUGIN_SIZE].partition(b"\0")
        if not (sep1 and sep2):
            raise ValueError(f"unterminated Plug-in field in record {pos // _PLUGIN_SIZE}")
        records.append((name, desc))
    return records


def build_plugins(data: bytes, new: dict[int, tuple[bytes | None, bytes | None]]) -> bytes:
    """Replace Plug-in fields, allowing 31 name and 95 description bytes."""
    records = parse_plugins(data)
    out = bytearray(data)
    for index, values in new.items():
        if not 0 <= index < len(records):
            raise ValueError(f"unknown Plug-in index {index}")
        pos = index * _PLUGIN_SIZE
        for value, old, size in zip(values, records[index], _PLUGIN_FIELDS, strict=True):
            if value is not None and value != old:
                if len(value) >= size or b"\0" in value:
                    raise ValueError(f"Plug-in {index} field must fit in {size - 1} bytes without NUL")
                out[pos:pos + size] = value.ljust(size, b"\0")
            pos += size
    return bytes(out)


DB_ID_BASE = 9000


def read_db_fileno(data: bytes) -> list[int]:
    """db_fileno.txt as the game reads it (tya_uml.c dbfileno_load): a line
    starting with digits is a page number, one starting with '-' a group
    separator (-1), any other line is skipped."""
    out = []
    for line in data.split(b"\n"):
        m = re.match(rb"\d+", line)
        if m:
            out.append(int(m.group()))
        elif line.startswith(b"-"):
            out.append(-1)
    return out


def db_groups(data: bytes) -> list[tuple[str, list[int]]]:
    """The index groups of db_fileno.txt: (label from its '//' comment, page numbers)."""
    labels = [m.decode("latin-1").strip() for m in re.findall(rb"^//\s*(.*)$", data, re.M)]
    groups, cur = [], []
    for v in read_db_fileno(data):
        if v == -1:
            groups.append(cur)
            cur = []
        else:
            cur.append(v)
    groups.append(cur)
    if len(labels) != len(groups):
        raise ValueError(f"db_fileno.txt: {len(labels)} labels for {len(groups)} groups")
    return list(zip(labels, groups))


def db_sort_key(title: str) -> str:
    """Alphabetical key after DIN 5007-1: umlauts and accents as the base letter,
    ß as ss, full-width digits as digits, punctuation ("…", quotes, dots, hyphens) ignored."""
    import unicodedata
    t = unicodedata.normalize("NFKC", title).replace("ß", "ss")
    t = "".join(c for c in unicodedata.normalize("NFD", t) if not unicodedata.combining(c))
    # punctuation does not count ("A.G.W.S." = "AGWS", "Zweit-Miltia" = "Zweitmiltia")
    return " ".join(re.sub(r"[^0-9a-z ]", "", t.casefold()).split())


def build_db_fileno(data: bytes, titles: dict[int, str]) -> bytes:
    """Rewrites db_fileno.txt so the database list is sorted by the (translated)
    titles: same groups and labels as the original (A..Z, '#' for the rest),
    each page in the group of its title's first letter. A letter without a
    group of its own (Q, X) joins the last group before it."""
    groups = db_groups(data)
    labels = [lab for lab, _ in groups]
    pages = [n for _, ns in groups for n in ns]
    letters = [lab for lab in labels if len(lab) == 1 and lab.isalpha()]
    rest = next((lab for lab in labels if lab not in letters), labels[-1])
    sorted_pages = {lab: [] for lab in labels}
    for n in sorted(pages, key=lambda n: (db_sort_key(titles.get(n, "")), n)):
        first = db_sort_key(titles.get(n, ""))[:1].upper()
        if first.isalpha() and first.isascii():
            cands = [lab for lab in letters if lab <= first]
            lab = cands[-1] if cands else letters[0]
        else:
            lab = rest
        sorted_pages[lab].append(n)
    out = []
    for i, lab in enumerate(labels):
        out.append(f"\n//\t{lab}\n")
        out.extend(f"{n}.uml,\n" for n in sorted_pages[lab])
        if i < len(labels) - 1:
            out.append("-1,\n")
    return "".join(out).encode("latin-1")


def _pixel_widths(raw: bytes, font, *, event: bool = False) -> list[int]:
    """Approximate original manual-line advances for the self-test summary."""
    from .text import check_proportional, units

    widths = []
    width = 0
    fixed = False
    compact = False
    pos = 0
    while pos < len(raw):
        code = raw[pos]
        if code < 0x20:
            end = _unit_end(raw, pos, len(raw), event=event)
            if code == 0x0A or (event and code == 0x1F):
                widths.append(width)
                width = 0
            elif code == 9:
                width = (width + 64) & -64
            elif code == 0x15 and raw[pos + 1:pos + 3] == b"\x02\x04":
                fixed = bool(raw[pos + 3])
            elif code == 8 and raw[pos + 1] == 0x88:
                width += int.from_bytes(raw[pos + 2:end], "big", signed=True)
            elif code == 0x18:
                compact = bool(raw[pos + 1])
            elif event and code == 0x1E:
                width += 20
        elif not event and raw[pos:pos + 2] in _AT_MARKERS:
            end = pos + 2
        else:
            end = pos + 1
            while end < len(raw) and raw[end] >= 0x20:
                if not event and raw[end:end + 2] in _AT_MARKERS:
                    break
                end += 1
            for unit in units(raw[pos:end]):
                if unit[0] in ("char", "space"):
                    hi, lo = unit[1:3]
                    if compact and (hi in (0xA3, 0xA4, 0xA5) or (hi, lo) in
                                    ((0xA1, 0xA6), (0xA1, 0xBC), (0xA1, 0xDD))):
                        width += 16
                    elif fixed and check_proportional(hi, lo) >= 0:
                        width += 10
                    else:
                        width += font.code_width(hi, lo)
        pos = end
    return widths + [width]


def _selftest() -> None:
    import json
    from pathlib import Path

    from .disc import Disc
    from .text import Font

    config = Path(__file__).resolve().parents[3] / "projects/xenosaga/a2t.local.json"
    iso = config.parent / json.loads(config.read_text(encoding="utf-8"))["games"]["ep1"]["iso"]
    disc = Disc(str(iso))

    def check(ok: bool, what: str) -> None:
        if not ok:
            raise AssertionError(what)

    with disc.f:
        font = Font(disc.read("font1.tex"))
        pages = {}
        kinds: Counter[str] = Counter()
        longest = {"mail": 0, "database": 0, "event": 0, "database ruler": 0}
        picture_count = 0
        for page_id in (*range(81), *range(9000, 9245)):
            path = f"umn/{page_id:04d}.uml"
            data = pages[page_id] = disc.read(path)
            page = parse_uml(data)
            is_mail = page_id < 9000
            check(build_uml(page) == data and build_uml(page, page.text) == data, path)
            pieces = split_uml_text(page.text, is_mail)
            check(b"".join(piece.raw for piece in pieces) == page.text, f"{path} text split")
            required = {"subject", "sender"} if is_mail else {"title"}
            check(required <= {piece.kind for piece in pieces}, f"{path} text fields")
            kinds.update(piece.kind for piece in pieces)
            picture_count += len(page.pictures)
            group = "mail" if is_mail else "database"
            for (line, _), width in zip(_lines(page.text), _pixel_widths(page.text, font), strict=True):
                key = "database ruler" if not is_mail and _separator(line) else group
                longest[key] = max(longest[key], width)

        for path, count in (("umn/header.lst", 81), ("umn/dbheader.lst", 245)):
            data = disc.read(path)
            records = parse_header_list(data)
            check(len(records) == count, f"{path} record count")
            check(build_header_list(records) == data, f"{path} round trip")
            check(build_header_list(sync_header_list(records, pages)) == data, f"{path} sync")

        for page_id in (78, 79):
            page = parse_uml(pages[page_id])
            longer = page.text + b"x" * 1000
            data = build_uml(page, longer)
            moved = parse_uml(data)
            check(moved.text == longer and moved.pictures == page.pictures, f"{page_id:04d} relocation")
            check(moved._picture_padding == page._picture_padding, f"{page_id:04d} JPEG gaps")
            for slot, _, _, jpeg in moved.pictures:
                offset = _picture_offset(moved.header, slot)
                check(offset > _picture_offset(page.header, slot) and offset % 16 == 0
                      and data[offset:offset + len(jpeg)] == jpeg, f"{page_id:04d} slot {slot} offset")

        mail_data = disc.read("umn/header.lst")
        records = parse_header_list(mail_data)
        page = parse_uml(pages[78])
        replacement = b"Subject: " + b"x" * 63 + b"\nSender: Test\n\n" + b"y" * 1000
        changed_data = build_uml(page, replacement)
        changed = sync_header_list(records, {78: changed_data})
        readback = next(r for r in parse_header_list(build_header_list(changed)) if r["id"] == 78)
        check(readback["header"] == changed_data[:_HEADER_SIZE]
              and readback["line1"] == replacement.split(b"\n")[0], "changed mail header sync")
        try:
            sync_header_list(records, {78: build_uml(page, replacement.replace(b"x\n", b"xx\n", 1))})
        except ValueError:
            pass
        else:
            raise AssertionError("overlong mail subject accepted")

        message_count = memo_count = 0
        for i in range(19):
            path = f"umn/event{i:02}.txt"
            data = disc.read(path)
            messages = parse_event(data)
            check(build_event(data, {}) == data, f"{path} empty round trip")
            check(build_event(data, {m.index: m.raw for m in messages}) == data, f"{path} equal round trip")
            message_count += len(messages)
            memo_count += sum(m.memo for m in messages)
            active = [m for m in messages if not m.memo]
            for m in active:
                longest["event"] = max(longest["event"], *_pixel_widths(m.raw, font, event=True))
            # The '2' after an escaped operand must not be eaten by the
            # greedy octal parser. Also test real line/page breaks and markup.
            sample = b"\n\r\x022 < \\\x0c\x80@@\r\x00\x1f\nNext page\x1f"
            index = active[0].index
            rebuilt = parse_event(build_event(data, {index: sample}))
            check(len(rebuilt) == len(messages) and rebuilt[index].raw == sample, f"{path} edit")
            check(all((a.raw, a.speaker, a.memo) == (b.raw, b.speaker, b.memo)
                      for a, b in zip(messages, rebuilt) if a.index != index), f"{path} untouched messages")

        data = disc.read("umn/db_fileno.txt")
        groups = db_groups(data)
        check(len(groups) == 25 and sum(len(g) for _, g in groups) == 245, "db_fileno.txt groups")
        titles = {n: f"{chr(65 + n % 26)}{n}" for _, g in groups for n in g}
        rebuilt = db_groups(build_db_fileno(data, titles))
        check([lab for lab, _ in rebuilt] == [lab for lab, _ in groups], "db_fileno.txt labels kept")
        check(sorted(n for _, g in rebuilt for n in g) == sorted(n for _, g in groups for n in g), "db_fileno.txt pages kept")
        check(all(lab == "#" or all(titles[n][0] == lab or lab == "P" and titles[n][0] == "Q"
                                    or lab == "W" and titles[n][0] == "X" for n in g) for lab, g in rebuilt),
              "db_fileno.txt grouping")

        data = disc.read("endou/umn/umntxt.bin")
        plugins = parse_plugins(data)
        check(len(plugins) == 6 and build_plugins(data, dict(enumerate(plugins))) == data, "Plug-in round trip")
        edit = b"x" * 31, b"y" * 95
        check(parse_plugins(build_plugins(data, {0: edit})) == [edit, *plugins[1:]], "Plug-in edit")
        try:
            build_plugins(data, {0: (b"x" * 32, None)})
        except ValueError:
            pass
        else:
            raise AssertionError("overlong Plug-in name accepted")

    print(f"UML: {len(pages)} pages, {picture_count} JPEGs, round trips and splits OK")
    print("Pieces: " + ", ".join(f"{kind}={count}" for kind, count in sorted(kinds.items())))
    print("Header lists: 81 mail + 245 database records, round trips and sync OK")
    print(f"Events: 19 files, {message_count} messages ({memo_count} memo), round trips and edits OK")
    print("Plug-ins: 6 records, round trip and edits OK. JPEG relocations: 0078 and 0079 OK")
    print("Longest manual lines (approx. px): " + ", ".join(f"{group}={px}" for group, px in longest.items()))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true", required=True, help="test against the configured EP1 disc")
    parser.parse_args()
    _selftest()
