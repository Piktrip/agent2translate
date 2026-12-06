"""Find and patch Xenosaga Episode I's compiled C strings, without relocating data.

This is a scanner for the recovered C sources, not a preprocessor or a C parser.
See the decomp's documentation/formats/text-and-fonts.md for the two renderers.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import lru_cache
import json
from pathlib import Path
import random
import re
import string
import struct

from . import text as game_text

_OVERLAYS = ("ov01", "ov02", "ov10", "ov11", "ov12")
_SOURCE_DIRS = ("main", "audio", *_OVERLAYS)
_BINARY = {part: f"{part.upper()}.OVL" if part in _OVERLAYS else "SLUS_204.69"
           for part in _SOURCE_DIRS}

# Direct inputs to menuFontIdxGet/menuDFontIdxGet (ov01/menu.c). In this font,
# #XX indexes stat.xtx directly, NOT text.py's proportional font escape map.
# PrintTagFont (src/main/end_print.c) draws sprites for these only; 0x01 at the
# start right-aligns, 0x03 + byte advances.
TAG_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 :/.-")


def tag_symbols() -> set[tuple[str, str]]:
    """(file, symbol) of the strings drawn with the tag font (tagfont.json, traced
    through the decomp)."""
    import json
    from pathlib import Path
    p = Path(__file__).with_name("tagfont.json")
    if not p.exists():
        return set()
    out = set()
    for e in json.loads(p.read_text())["symbols"]:
        if e.get("symbol"):
            out.add((e["file"], e["symbol"]))
        elif e.get("literal") is not None:          # inline literal: (file, function, bytes)
            out.add((e["file"], e["function"], e["literal"].encode("latin-1")))
    return out


BATTLE_NAME_CHARS = frozenset(string.ascii_letters + string.digits + " .'/-／　・＾")
BATTLE_NAME_CELL_WIDTH = 10

# First field of an EthName row is the name, not either help/initial pointer.
_UNIT_TABLES = {"enemyNameTbl", "playerNameTbl", "ziggyName"}
_GUIDE_TABLES = {"nrmNameTbl", "spcNameTbl", "wepNameTbl"}
_GUIDE_ATTRS = {"atr1Name", "atr2Name", "atr3Name"}
_GUIDE_LABELS = {"menuEndText", "menuText", "menuJpText2", "menuJpText3"}
_OTHER_NAME_TABLES = {
    "ethNameTbl", "itmNameTbl", "sklNameTbl", "accNameTbl", "bltNameTbl",
    "engNameTbl", "frmNameTbl", "ba", "ma", "bb", "mb", "aa1", "aa2", "ab",
}


@dataclass
class CString:
    file: str
    line: int
    symbol: str | None
    decl_size: int | None
    raw: bytes
    span: tuple[int, int]
    function: str | None
    callee: str | None
    users: list[str]
    visible: bool = False
    kind: str = ""
    box: str = ""
    reason: str = ""
    bin: str | None = None
    offset: int | None = None
    slot: int | None = None
    _table: str | None = field(default=None, init=False, repr=False)
    _calls: tuple[str, ...] = field(default=(), init=False, repr=False)
    _battle_width: int | None = field(default=None, init=False, repr=False)
    _named: bool = field(default=False, init=False, repr=False)
    _help: bool = field(default=False, init=False, repr=False)
    _tag: bool = field(default=False, init=False, repr=False)
    _ranges: tuple[tuple[int, int], ...] = field(default=(), init=False, repr=False)
    _va: tuple[int, ...] = field(default=(), init=False, repr=False)
    _location: str = field(default="", init=False, repr=False)

    @property
    def allowed_chars(self) -> frozenset[str] | None:
        """Direct glyphs for battle_name, separate from raw #XX sprite escapes."""
        return BATTLE_NAME_CHARS if self.box == "battle_name" else None

    @property
    def battle_max_bytes(self) -> int | None:
        """The HUD centers by strlen, not Unicode characters or glyph count."""
        return (self._battle_width or 16) if self.box == "battle_name" else None


@dataclass
class Segment:
    offset: int
    slot: int
    raw: bytes


# Comments and character constants must be skipped lexically, not stripped from
# source. Keep a barrier at directives so #if/#else alternatives aren't joined.
_TOKEN = re.compile(
    r"(?P<pp>^[ \t\f\v]*\#(?:\\\r?\n|[^\n])*\n?)"
    r"|(?P<comment>/\*.*?\*/|//(?:\\\r?\n|[^\n])*)"
    r"|(?P<string>(?:u8|[LuU])?\"(?:\\(?:\r?\n|.)|[^\"\\\r\n])*\")"
    r"|(?P<char>(?:[LuU])?'(?:\\(?:\r?\n|.)|[^'\\\r\n])*')"
    r"|(?P<word>[A-Za-z_$][\w$]*)"
    r"|(?P<num>[0-9][\w.]*)"
    r"|(?P<splice>\\\r?\n)"
    r"|(?P<other>\S)", re.M | re.S | re.ASCII,
)
_ESCAPE = re.compile(r"\\(?:\r?\n|[0-7]{1,3}|x[0-9a-fA-F]+|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)", re.S)
_SIMPLE_ESCAPES = dict(zip("abfnrtv\\\"'?e", b"\a\b\f\n\r\t\v\\\"'?\x1b"))
_WORD = r"[A-Za-z_$][\w$]*"
_ARRAY = re.compile(rf"(?:(?:static|const|volatile|extern|register|signed|unsigned) )*"
                    rf"char (?:(?:const|volatile) )*({_WORD}) \[ (.*?)\s*\]")
_DECL = re.compile(rf"({_WORD})(?: \[ [^\[\]]*\s*\])*\Z")
_NOT_CALLS = {
    "if", "while", "for", "switch", "return", "sizeof", "_Alignof", "case",
    "__attribute__", "__declspec",
}
_ASM_CALL = re.compile(r"(?:__)?asm(?:__)?|(?:__)?volatile(?:__)?|(?:INCLUDE|GLOBAL)_ASM")
_DEBUG_CALL = re.compile(
    r"(?:sce|sn|dbg|sys|d|k)?(?:v?printf|fprintf|vfprintf|puts|putchar|perror)|"
    r"(?:_+)?(?:assert\w*|assertion\w*)|(?:DB_print\w*|tracePrint|XrgLog|SsdDbg\w*)|"
    r"(?:\w*(?:Debug|Dbg|Dprintf)(?:Print|Printf|Log|Output)\w*)", re.I,
)
_UI_CALL = re.compile(
    r"xglFont(?:Print\w*|Put\w*|SetString)|eMessage(?:Set|Cpy|Cat|TextChange)"
    r"|endPrint\w*|eTagFontSet|menuFontPut|TWSYS\w*|PoWindowMessage|RgFontStr",
    re.I,
)
_KEY_CALL = re.compile(
    r"(?:__builtin_)?(?:sscanf|strn?cmp|strn?casecmp|strstr|memcmp)|loadConstString"
    r"|initWrapperClass|RgReadTextFindParagraph|CardFread|replacePathExt", re.I,
)



def _source(path: Path) -> str:
    return path.read_bytes().decode("utf-8", "surrogateescape")


def _bytes(value: str) -> bytes:
    # Non-ASCII source characters are uncommon; use the decomp's EUC-JP game
    # encoding for those which can be represented, retaining legacy byte files.
    try:
        return value.encode("euc_jp", "surrogateescape")
    except UnicodeEncodeError:
        return value.encode("utf-8", "surrogateescape")


def _decode_literal(token: str) -> bytes:
    # Phase 2 removes newlines before escape recognition, even in a hex/octal escape.
    value = re.sub(r"\\\r?\n", "", token[token.index('"') + 1:-1])
    result = bytearray()
    last = 0
    for m in _ESCAPE.finditer(value):
        result += _bytes(value[last:m.start()])
        esc = m[0][1:]
        if esc[0] in "01234567":
            result.append(int(esc, 8) & 255)
        elif esc.startswith("x") and len(esc) > 1:
            result.append(int(esc[1:], 16) & 255)
        elif esc[0] in "uU" and len(esc) > 1:
            result += _bytes(chr(int(esc[1:], 16)))
        elif esc in _SIMPLE_ESCAPES:
            result.append(_SIMPLE_ESCAPES[esc])
        else:  # GCC's ordinary treatment of unknown escapes
            result += _bytes(esc)
        last = m.end()
    result += _bytes(value[last:])
    return bytes(result)


def _array_size(expr: str, raw: bytes) -> int:
    try:
        # Numeric recovered declarations, including C's leading-zero octal.
        number = re.sub(r"[uUlL]+$", "", expr)
        return int(number, 8 if re.fullmatch(r"0[0-7]+", number) else 0)
    except ValueError:
        # [] is inferred. Macro dimensions are not evaluated; use the
        # minimum provable extent, not the space that follows the array.
        return len(raw) + 1


def _scan_file(text: str, file: str, references: dict, table_fields: dict) -> list[CString]:
    ts = [m for m in _TOKEN.finditer(text) if m.lastgroup not in ("comment", "splice")]
    newlines = [m.start() for m in re.finditer("\n", text)]
    found = []
    function = possible_function = None
    # Each parenthesis carries the closest possible call. Grouping and casts
    # don't hide an enclosing call, but an inner call takes precedence.
    parens: list[str | None] = []
    depth = 0
    boundary = 0
    assignment = None
    table = None
    table_depth = 0
    previous = ""
    i = 0
    while i < len(ts):
        m = ts[i]
        token = m[0]
        if m.lastgroup == "pp":
            i += 1
            continue
        if m.lastgroup == "string":
            j = i + 1
            while j < len(ts) and ts[j].lastgroup == "string":
                j += 1
            raw = b"".join(_decode_literal(t[0]) for t in ts[i:j])
            sole_braced = (previous == "{" and table_depth == depth
                           and j < len(ts) and ts[j][0] == "}")
            match = _ARRAY.fullmatch(assignment[0]) if assignment and (
                previous == "=" or sole_braced) else None
            symbol = match[1] if match else None
            size = _array_size(match[2], raw) if match else None
            callee = next((name for name in reversed(parens) if name), None)
            cs = CString(file, bisect_left(newlines, m.start()) + 1, symbol, size, raw,
                         (m.start(), ts[j - 1].end()), function, callee, [])
            cs._table = table or (assignment[1] if assignment and previous == "=" else None)
            found.append(cs)
            previous = token
            i = j
            continue
        if m.lastgroup == "word":
            call = next((name for name in reversed(parens) if name), None)
            if function:
                users, calls = references[token]
                users.add(function)
                if call:
                    calls.add(call)
            if table and table in table_fields:
                # The only nested brace in an EthName row is its pair of
                # help/initial pointers. Flat arrays and pointer aliases use
                # all their fields.
                table_fields[table].add((token, depth - table_depth))
            elif assignment and assignment[1] == "ziggyName":
                table_fields["ziggyName"].add((token, 0))
        elif token == "(":
            name = previous if re.fullmatch(_WORD, previous) and previous not in _NOT_CALLS else None
            if depth == 0 and not parens and not assignment and name:
                possible_function = name
            parens.append(name)
        elif token == ")":
            if parens:
                parens.pop()
        elif token == "=" and not parens and table is None:
            # At '=' only ordinary declarations can match _ARRAY. Keep the
            # table name for inline pointer/struct initializers as context.
            prefix = " ".join(t[0] for t in ts[boundary:i] if t.lastgroup != "pp")
            decl = _DECL.search(prefix)
            assignment = (prefix, decl[1] if decl else None)
        elif token == "{":
            depth += 1
            if depth == 1 and possible_function and not assignment:
                function = possible_function
                possible_function = None
            if assignment and not table and previous == "=":
                table, table_depth = assignment[1], depth
            boundary = i + 1
        elif token == "}":
            if table and depth == table_depth:
                table = None
            depth -= 1
            if depth == 0:
                function = possible_function = None
            boundary = i + 1
        elif token == ";":
            boundary = i + 1
            assignment = possible_function = None
        previous = token
        i += 1
    return found


# Optional hints from the decomp's Splat splits and recovered D_... labels.
# Neither is authoritative without an exact byte match in the user's binary.
_SYMBOL_ADDRESS = re.compile(rf"^\s*({_WORD})\s*=\s*(0x[0-9a-f]+)\s*;", re.I | re.M)
_SPLIT = re.compile(r"^\s*- \[(0x[0-9a-f]+)(?:,\s*(\w+),\s*([^\]\s]+))?\]", re.I | re.M)


def _hints(root: Path, part: str):
    ranges = defaultdict(list)
    addresses = defaultdict(list)
    cfg = root / "config"
    split = cfg / "split" / f"{part}.yaml"
    if split.is_file():
        entries = _SPLIT.findall(_source(split))
        for (start, section, label), (end, _, _) in zip(entries, entries[1:]):
            if section in {"rodata", "data", "sdata", "rdata"} and int(start, 16) < int(end, 16):
                ranges[label.split("/")[-1].split("__")[0]].append((int(start, 16), int(end, 16)))
    symbols = cfg / "symbols" / f"{part}.txt"
    if symbols.is_file():
        for symbol, address in _SYMBOL_ADDRESS.findall(_source(symbols)):
            addresses[symbol].append(int(address, 16))
    renames = cfg / "symbols" / f"{part}.renames.json"
    if renames.is_file():
        for label, symbol in json.loads(_source(renames)).get("renames", {}).items():
            if re.fullmatch("D_[0-9a-fA-F]+", label):
                addresses[symbol].append(int(label[2:], 16))
    return ranges, addresses


def scan_sources(decomp_dir: str) -> list[CString]:
    """Collect ordinary narrow C literals and best-effort lexical users."""
    root = Path(decomp_dir)
    references = defaultdict(lambda: (set(), set()))
    strings = []
    battle = {}
    names, help_texts = set(), set()
    for part in _SOURCE_DIRS:
        ranges, addresses = _hints(root, "main" if part == "audio" else part)
        for path in sorted((root / "src" / part).rglob("*.c")):
            file = path.relative_to(root).as_posix()
            fields = {}
            if file == "src/ov01/data_eth_name_get.c":
                fields = {name: set() for name in _UNIT_TABLES | _GUIDE_TABLES | _OTHER_NAME_TABLES}
            elif file == "src/ov01/menu.c":
                fields = {name: set() for name in _GUIDE_ATTRS}
            local = _scan_file(_source(path), file, references, fields)
            strings.extend(local)
            for cs in local:
                cs._ranges = tuple(ranges[path.stem])
                cs._va = tuple(dict.fromkeys(addresses[cs.symbol])) if not cs.function else ()
            for table, refs in fields.items():
                for symbol, depth in refs:
                    if table in _UNIT_TABLES:
                        battle[file, symbol] = 16
                    elif table in _GUIDE_ATTRS or (table in _GUIDE_TABLES and depth == 1):
                        battle.setdefault((file, symbol), 17)
                    elif table in _OTHER_NAME_TABLES and depth < 2:
                        names.add((file, symbol))
                    else:
                        help_texts.add((file, symbol))
    for cs in strings:
        name = cs.symbol or cs._table
        if name:
            users, calls = references.get(name, ((), ()))
            if cs.symbol:
                cs.users = sorted(users)
            cs._calls = tuple(sorted(calls))
        key = (cs.file, cs.symbol)
        cs._battle_width = battle.get(key)
        if cs.file == "src/ov01/menu.c" and cs.symbol in _GUIDE_LABELS:
            cs._battle_width = 17
        if cs.callee == "menuFontPut":
            cs._battle_width = 16 if cs.function == "monsNameDisp" else 17
        cs._named, cs._help = key in names, key in help_texts
        cs._tag = cs.callee == "eTagFontSet" or "eTagFontSet" in cs._calls
    return strings


# spcode_0 and spCodeParameterSizeTable in main/xgl_font.c. eMessage's
# private 0x1E icon has an operand in 0..3. The base font does not use 0x1E
# at all, so the valid icon form is recognizable even through pointer tables.
# eTagFontSet has a different byte grammar (end_print.c PrintTagFont).
_OPERANDS = (0, 1, 1, 1, 1, 1, 3, 0, -1, 0, 0, 0, 3, 1, 5, 3,
             5, 6, 2, 2, 0, -1, 0, 7, 1, 1, 0, 1, 0, 0, 0, 0)


def _game_units(raw: bytes, tag: bool = False):
    """Yield (offset, exclusive end) of a NUL or a complete display unit."""
    i = 0
    while i < len(raw):
        b = raw[i]
        n = 1
        if tag:
            n = 2 if b == 3 else 1
        elif b == 8 and i + 1 < len(raw):
            flags = raw[i + 1]
            n = 2 + sum(size for bit, size in enumerate((2, 2, 3, 2, 2)) if flags & (1 << bit))
        elif b == 0x15 and i + 1 < len(raw):
            n = 2 + raw[i + 1]
        elif b == 0x1E and i + 1 < len(raw) and raw[i + 1] < 4:
            n = 2
        elif 0 < b < 0x20:
            n = 1 + max(0, _OPERANDS[b])
        elif b >= 0xA1 and i + 1 < len(raw) and 0xA1 <= raw[i + 1] <= 0xFE:
            n = 2
        elif b == 35:
            if raw[i:i + 2] == b"##":
                n = 2
            elif re.fullmatch(rb"#[0-9a-fA-F]{2}", raw[i:i + 3]):
                n = 3
        yield i, min(i + n, len(raw))
        i += n


_PRINTF = re.compile(
    rb"%%|%(?:[1-9]\d*\$)?[-+#0 ']*(?:\*(?:[1-9]\d*\$)?|\d+)?"
    rb"(?:\.(?:\*(?:[1-9]\d*\$)?|\d*))?(?:hh|ll|[hljztL])?[diouxXfFeEgGaAcspn]"
)


def _plain(raw: bytes, tag: bool = False) -> bytes:
    chunks = []
    for i, j in _game_units(raw, tag):
        if raw[i] >= 0x20 or raw[i] in (0, 9, 10):
            chunks.append(raw[i:j])
        else:
            chunks.append(b"\0")  # no fake conversion across a control code
    return b"".join(chunks)


def printf_conversions(raw: bytes) -> list[str]:
    """The original %-directives in order, including %% for a literal percent."""
    return [m[0].decode("ascii") for m in _PRINTF.finditer(_plain(raw))]


_DEBUG_FILE = (
    "debug*.c", "dbg*.c", "db_*.c", "*_debug*.c", "*_test*.c", "test*.c",
    "rg_heap.c", "matrix_print.c", "sef_print.c", "*_dbg.c", "ssd_trap.c",
    "m_cam.c", "enemy_system_init.c",
)
_UI_FILE = (
    "menu*.c", "e_battle_win*.c", "ether_tree.c", "game_over.c", "game_end*.c",
    "save*.c", "load*.c", "sv_*.c", "et_*.c", "tya_*.c", "card_*.c", "casino*.c",
    "e_message.c", "seisan*.c", "party.c", "name_entry*.c", "mini_g.c",
    "cajino_get.c", "tsk_umn_*.c",
)
# These units contain names of models/sound banks, Java VM metadata, or
# parser keywords rather than dialogue/name data. Keep renderer evidence if a
# future decomp introduces a mixed-use string in one of these units.
_INTERNAL_FILE = {
    "look_at_player.c", "data_unit_org_get.c", "snd.c", "jni.c", "layout.c",
    "init_vm.c", "runtime.c", "msg_init.c", "rg_actor_charid.c", "rg_shot_db.c",
    "rg_motion_info_db.c", "xrg_event.c", "xgl_cd.c", "control_entry.c", "srs.c",
    "res_get_path.c", "umn_event_text_symbol_check.c", "rg_weapon_db.c",
    "rg_camera.c", "rg_robot_spec.c", "rg_bg_builder.c", "rg_filesys.c",
    "rg_battle_common_data.c", "xrg_sysinit.c", "script.c", "ssd_data.c",
}
_DEBUG_TEXT = re.compile(
    r"^(?:\*\*|(?:ERROR|WARNING|DEBUG|ASSERT)\s*[:!]|(?:assert|sizeof)\s*\()"
    r"|^--+\s*(?:err|dump)\b"
    r"|\b\w+\s*(?:!=|==|->)\s*(?:NIL|NULL|0|\w+->\w+)\b", re.I,
)
_DEBUG_SYMBOL = re.compile(
    r"(?:Assert\w*|Debug\w*|Dump\w*|Log)(?:Text|Format|String)?$"
    r"|(?:Disk|Disc|Build)DateText$|(?:Err|Error|Warning)Format$", re.I,
)
_RESOURCE = re.compile(
    r"^(?:[a-z]:[\\/]|(?:data|cdrom0?|host0?|mc[01]|hdd\d*|pfs\d*)[:\\/])"
    r"|^xenosaga\.[0-9]{2}$"
    r"|^[\w./\\%+ $*-]*\.(?:c|h|s|cpp|elf|ovl|irx|img|pdb|bin|dat|tbl|txt|xml|"
    r"mif|evt|tex|xtx|tim|tm2|pac|pck|str|wav|vag|adx|pss|psq|seq|mot|anm|"
    r"xgm|lzs|uml|mnu|db|fnt|rel|ini|cfg|lex|jnt|bmp|bxx|smd|swd|sed|"
    r"ptcl|rc|euc|mdl|anm|anm2|vif|vu)(?:;\d+)?$", re.I,
)
_PATH = re.compile(r"^[\w.%-]+(?:[/\\][\w.%-]+)+(?:;\d+)?$")
_JAVA_SIG = re.compile(r"\((?:\[*[BCDFIJSZ]|\[*L[\w/$]+;)*\)(?:V|\[*[BCDFIJSZ]|\[*L[\w/$]+;)")
_IDENT = re.compile(r"(?:[a-zA-Z]\w*_[\w$]+|[a-z]\w*[A-Z][\w$]*|[A-Z]{2,}_?\d{2,})\Z")
_INTERNAL_SYMBOL = re.compile(
    r"(?:File(?:Name|Path)|Path(?:Name)?|Signature|ClassName|MethodName|"
    r"(?:Picture|Texture|Archive)Name|OpcodeName\w*|Keyword\w*|Token\w*"
    r"|SourcePath|TagName)(?:Text|Str|Format)?$", re.I,
)
_OV12_KEYS = re.compile(
    r"(?:help(?:Pic|Page)\d+\w*Name|(?:main|event|equipType)WeaponName\w+"
    r"|robotCommandName\w+|equipType(?:Left|Right|Back)Text)$", re.I,
)
_UI_SYMBOL = re.compile(r"(?:menu|help|prompt|message|caption|guide|title|msg)", re.I)
_NAME_SYMBOL = re.compile(r"(?:Character|Enemy|Item|Skill|Ether|Player|Weapon|Tech)Name(?!Get)", re.I)


def _matches(patterns, value: str, also: str = "") -> bool:
    return any(fnmatchcase(value, p) or (also and fnmatchcase(also, p)) for p in patterns)


# Fallback filters for readable literals that reach no known UI path
# (tuned on the review list): diagnostics, file system and parser messages.
_DEBUG_PROSE = re.compile(
    r"%p|->|\w = %|^\s*/|,PFS|^[A-Z][A-Za-z0-9]+: |"
    r"^(?:unknown|unknow|invalid|cannot|can't|not exist|not find|not have|already|over |"
    r"too many|there is|allocate|hoge|muri|who are you|global studio|vec\(|vector\(|eff over|"
    r"char id|character '|weapon not|this game is)", re.I)
_ROBOT_DEBUG_FILES = ("src/ov12/rg_robot", "src/ov12/xrg_", "src/ov12/rg_draw",
                      "src/ov12/rg_main", "src/ov12/rg_particle", "src/ov12/rg_read_text",
                      "src/ov12/rg_shot", "src/ov12/rg_vector", "src/ov12/rg_bxx",
                      "src/ov12/rg_actor", "src/ov12/rg_battle_init", "src/ov12/rg_text_info")
_UI_WORDS = re.compile(r"(?:Label|Text|Caption|Title|Message|Help|Prompt)\d*$")


def classify(strings: list[CString], cfg: dict | None = None) -> None:
    """Prefer game UI/data flow. Config excludes win over config includes."""
    cfg = cfg or {}
    for cs in strings:
        file = cs.file.rsplit("/", 1)[-1]
        symbol = cs.symbol or ""
        raw = _plain(cs.raw, cs._tag)
        prose = game_text.decode(raw.replace(b"\0", b" ")).strip()
        callee = cs.callee or ""
        uses = set(cs._calls) | {callee}
        ui_use = any(_UI_CALL.fullmatch(use) for use in uses)
        debug_use = any(_DEBUG_CALL.fullmatch(use) for use in uses)
        ui_context = _matches(_UI_FILE, file) or bool(_UI_SYMBOL.search(symbol))
        included = bool(symbol and _matches(cfg.get("include_symbols", []), symbol))
        excluded = (_matches(cfg.get("exclude_files", []), cs.file, file)
                    or bool(symbol and _matches(cfg.get("exclude_symbols", []), symbol)))

        if excluded:
            kind, reason = "ident", "configuration exclusion"
        elif not included and _ASM_CALL.fullmatch(callee):
            kind, reason = "asm", "inline assembly or constraint"
        elif not included and _matches(_DEBUG_FILE, file):
            kind, reason = "debug", "debug/test translation unit"
        elif not included and cs.decl_size == len(cs.raw):
            kind, reason = "ident", "byte table with no terminating NUL"
        elif not included and (not cs.raw or not prose):
            kind, reason = "ident", "empty, blank, or control-only"
        elif cs._battle_width:
            kind, reason = "battle_name", "feeds menuFontPut"
        elif included:
            kind, reason = "ui", "configuration inclusion"
        elif ((_DEBUG_TEXT.search(prose) and not ui_use) or (debug_use and not ui_use)
              or _DEBUG_SYMBOL.search(symbol) and not ui_use):
            kind, reason = "debug", "diagnostic output, assertion, or debug routine"
        elif (symbol in {"menuJpText4", "menuJpText5"}
              or symbol.startswith("menu0123456789")
              or _RESOURCE.search(prose) or _JAVA_SIG.fullmatch(prose)
              or bool(game_text.TAG_RE.fullmatch(prose))
              or _INTERNAL_SYMBOL.search(symbol)
              or (file in _INTERNAL_FILE or any(_KEY_CALL.fullmatch(use) for use in uses)
                  or _OV12_KEYS.fullmatch(symbol) or (_PATH.fullmatch(prose) and not ui_context))
              and not ui_use):
            kind, reason = "ident", "resource, lookup key, signature, or parser data"
        elif cs._named or _NAME_SYMBOL.search(symbol):
            kind, reason = "name", "name table or name label"
        elif cs._help:
            if re.fullmatch(r"[A-Z0-9]", prose):
                kind, reason = "ident", "name-table index initial"
            else:
                kind, reason = "ui", "name-table help text"
        elif re.search(r"[ぁ-ヶ一-龯]", prose):
            # kana/kanji: developer text of the Japanese original, not shown in
            # the US release (and not translatable with the Latin font anyway)
            kind, reason = "debug", "Japanese text"
        elif (ui_use or ui_context) and (re.search(r"[A-Za-z0-9ぁ-龯]", prose)
                                        or ui_use):
            kind, reason = "ui", "UI renderer" if ui_use else "menu or message context"
        elif re.search(r"[ぁ-龯]", prose) and not re.search(r"[A-Za-z]{2}", prose):
            kind, reason = "debug", "Japanese outside a known UI path"
        elif (_IDENT.fullmatch(prose) or not re.search(r"[A-Za-z]", prose)):
            kind, reason = "ident", "code-like or non-text literal"
        elif (_DEBUG_PROSE.search(prose) or file.startswith(_ROBOT_DEBUG_FILES)
              and not _UI_WORDS.search(symbol)):
            kind, reason = "debug", "diagnostic wording (review fallback)"
        elif b" " not in raw and not re.search(r"(?:Label|Text|Caption|Title)\d*$", symbol):
            kind, reason = "ident", "single token without a UI symbol name"
        elif re.search(rb"[a-zA-Z]{2}", _PRINTF.sub(b"", raw)):
            kind, reason = "ui", "readable text; review renderer"
        else:
            kind, reason = "ident", "bare format or token"
        cs.kind, cs.reason = kind, reason
        cs.visible = kind in {"ui", "name", "battle_name"}
        cs.box = kind if cs.visible else ""


def _elf_loads(data: bytes):
    """ELF32 little-endian PT_LOAD records: (virtual address, offset, size)."""
    if len(data) < 52 or not data.startswith(b"\x7fELF\1\1"):
        return []
    start, = struct.unpack_from("<I", data, 28)
    stride, count = struct.unpack_from("<HH", data, 42)
    if stride < 32 or start + stride * count > len(data):
        return []
    return [(vaddr, offset, size)
            for typ, offset, vaddr, _, size in (
                struct.unpack_from("<5I", data, start + i * stride) for i in range(count))
            if typ == 1 and offset + size <= len(data)]


def _needle(cs: CString, capacity: int) -> bytes:
    n = len(cs.raw) + 1
    if n > capacity or (cs.decl_size is not None and not n <= cs.decl_size <= capacity):
        return b""
    return cs.raw.ljust(cs.decl_size if cs.decl_size is not None else n, b"\0")


def _hits(data: bytes, match: bytes, ranges, aligned: bool):
    hits = set()
    for lo, hi in ranges:
        at = data.find(match, lo, hi)
        while at >= 0:
            if not aligned or at % 4 == 0:
                hits.add(at)
                if len(hits) > 1024:
                    return None  # short/common byte patterns are not anchors
            at = data.find(match, at + 1, hi)
    return tuple(sorted(hits))


def _ordered_matches(rows):
    """For an array run, agree on the earliest and latest feasible placement."""
    earliest = []
    end = -1
    for _, size, candidates in rows:
        k = bisect_left(candidates, end)
        if k == len(candidates):
            return {}
        start = candidates[k]
        earliest.append(start)
        end = start + size
    fixed = {}
    limit = float("inf")
    for (i, size, candidates), first in zip(reversed(rows), reversed(earliest)):
        start = candidates[bisect_left(candidates, limit - size + 1) - 1]
        if start == first:
            fixed[i] = start
        limit = start
    return fixed


def locate(strings: list[CString], binaries: dict[str, bytes]) -> None:
    """Locate exact slots, preferring symbol addresses and same-object order.

    Data offsets are never inferred from the source alone. If more than one
    byte match survives the available evidence, leave it unpatchable.
    """
    files = defaultdict(list)
    for cs in strings:
        cs.bin = cs.offset = cs.slot = None
        cs._location = ""
        files[cs.file].append(cs)
    loads = {bin_name: _elf_loads(data) for bin_name, data in binaries.items()}

    @lru_cache(maxsize=16384)
    def hits(bin_name, pattern, ranges, aligned):
        return _hits(binaries[bin_name], pattern, ranges, aligned)

    placements = defaultdict(list)
    for file, group in files.items():
        if not any(cs.visible for cs in group):
            continue
        bin_name = _BINARY.get(file.split("/")[1]) if file.startswith("src/") else None
        if bin_name not in binaries:
            for cs in group:
                cs._location = "binary unavailable"
            continue
        data = binaries[bin_name]
        whole = ((0, len(data)),)
        elf = bool(loads[bin_name])
        group.sort(key=lambda cs: cs.span)
        records = []
        for cs in group:
            named = cs.symbol is not None
            if not cs.visible and not named:
                continue
            pattern = _needle(cs, len(data))
            # All-zero named arrays can only be resolved by a symbol address.
            if not pattern:
                cs._location = "literal does not fit its declaration"
                continue
            exact = tuple(sorted({offset + va - base for va in cs._va
                                  for base, offset, size in loads[bin_name]
                                  if base <= va and va + len(pattern) <= base + size
                                  and data.startswith(pattern, offset + va - base)}))
            if exact:
                candidates, strength = exact, 3
            elif not any(cs.raw):
                cs._location = "no nonzero match key"
                continue
            else:
                candidates = hits(bin_name, pattern, cs._ranges, elf and not named) if cs._ranges else ()
                strength = 2 if candidates else 1
                if candidates == ():
                    # An unrelated occurrence of a tiny string (or of a suffix)
                    # is not evidence that an object emitted that string.
                    if cs._ranges and len(cs.raw) < 4:
                        cs._location = "no match in the source object's ranges"
                        continue
                    candidates = hits(bin_name, pattern, whole, elf and not named)
                if candidates is None:
                    cs._location = "ambiguous: too many matches"
                    continue
            if not candidates:
                cs._location = "no exact byte match"
                continue
            records.append((cs, pattern, candidates, strength))

        # In a file's array sequence, the nearest fixed predecessor and
        # successor constrain duplicates. Use only evidence in the same split
        # (or no split when the decomp lacks this metadata). Arrays in unrelated
        # ELF sections have no shared source order.
        anchors = defaultdict(list)
        for i, (cs, pattern, candidates, strength) in enumerate(records):
            if cs.symbol and len(candidates) == 1 and (strength > 1 or not cs._ranges):
                start, = candidates
                section = next((r for r in cs._ranges if r[0] <= start < r[1]), None)
                anchors[section].append((i, start, start + len(pattern)))
        runs = defaultdict(list)
        for i, (cs, pattern, candidates, strength) in enumerate(records):
            if len(candidates) < 2 or not cs.symbol or strength == 3:
                continue
            sections = {next((r for r in cs._ranges if r[0] <= at < r[1]), None)
                        for at in candidates}
            if len(sections) != 1 or (cs._ranges and sections == {None}):
                continue
            section, = sections
            aa = anchors[section]
            k = bisect_left(aa, (i,))
            before = aa[k - 1][2] if k else (section or whole[0])[0]
            after = aa[k][1] if k < len(aa) else (section or whole[0])[1]
            viable = tuple(at for at in candidates if before <= at <= after - len(pattern))
            if viable:
                runs[section, k].append((i, len(pattern), viable))
        by_order = {i: at for rows in runs.values() for i, at in _ordered_matches(rows).items()}
        for i, (cs, pattern, candidates, strength) in enumerate(records):
            if i in by_order:
                candidates = (by_order[i],)
                strength = max(strength, 2)
            if len(candidates) != 1:
                cs._location = f"ambiguous: {len(candidates)} byte matches"
                continue
            start, = candidates
            end = start + len(pattern)
            placements[bin_name].append((start, end, cs, strength))

    # Don't allow a match inside another object's string. If a standalone
    # literal is pooled with an exact copy, share the extent, never let padding
    # run into an independently located object. Non-visible arrays also guard
    # their bytes. With equally good overlapping evidence, refuse both.
    for bin_name, entries in placements.items():
        entries.sort(key=lambda e: (e[0], e[1]))
        data = binaries[bin_name]
        rejected = set()
        for i, (start, end, cs, strength) in enumerate(entries):
            for j in range(i + 1, len(entries)):
                start2, end2, cs2, strength2 = entries[j]
                if start2 >= end:
                    break
                if start == start2 and cs.raw == cs2.raw and (end == end2 or not (cs.symbol and cs2.symbol)):
                    if cs.visible != cs2.visible:
                        rejected.add(i if cs.visible else j)
                    continue
                if strength <= strength2:
                    rejected.add(i)
                if strength2 <= strength:
                    rejected.add(j)
        starts = sorted({entry[0] for entry in entries})
        named_ends = {}
        for start, end, cs, _ in entries:
            if cs.symbol:
                named_ends[start] = min(named_ends.get(start, end), end)
        for i, (start, end, cs, _) in enumerate(entries):
            if i in rejected:
                cs._location = "ambiguous: overlaps another literal"
                continue
            if not cs.visible:
                continue
            if cs.decl_size is None:
                next_start = bisect_left(starts, start + 1)
                padded = (end + 3) & ~3
                if (padded <= named_ends.get(start, len(data))
                        and (next_start == len(starts) or padded <= starts[next_start])
                        and not any(data[end:padded])):
                    end = padded
            cs.bin, cs.offset, cs.slot = bin_name, start, end - start
            cs._location = "located"


def segments(cs: CString) -> list[Segment]:
    """Split at true terminators, charging intervening NUL padding to the prior slot."""
    total = cs.slot if cs.slot is not None else (
        cs.decl_size if cs.decl_size is not None else len(cs.raw) + 1)
    if total < len(cs.raw) + 1:
        raise ValueError("literal does not fit its slot with a terminating NUL")
    spans = []
    start = 0
    for i, _ in _game_units(cs.raw, cs._tag):
        if cs.raw[i] == 0:
            if i > start or not spans:
                spans.append((start, cs.raw[start:i]))
            start = i + 1
    if start < len(cs.raw) or not spans:
        spans.append((start, cs.raw[start:]))
    return [Segment(at, (spans[i + 1][0] if i + 1 < len(spans) else total) - at, raw)
            for i, (at, raw) in enumerate(spans)]


def c_literal(raw: bytes) -> str:
    """Use three-digit octal so an escape cannot consume the next digit."""
    escapes = {10: r"\n", 34: r'\"', 92: r"\\"}
    body = "".join(escapes.get(b, chr(b) if 32 <= b < 127 else f"\\{b:03o}") for b in raw)
    # Prevent legacy C trigraph conversion without changing the decoded bytes.
    body = re.sub(r"\?(?=\?[=/'()!<>-])", r"\\?", body)
    return '"' + body + '"'


def patch_source(text: str, cs: CString, new_raw: bytes) -> str:
    """Replace only the original token span. An unchanged value is a true no-op."""
    start, end = cs.span
    if not 0 <= start < end <= len(text):
        raise ValueError("literal span outside source")
    tokens = [m for m in _TOKEN.finditer(text[start:end])
              if m.lastgroup not in ("comment", "splice")]
    if (not tokens or tokens[0].start() != 0 or tokens[-1].end() != end - start
            or any(t.lastgroup != "string" for t in tokens)
            or b"".join(_decode_literal(t[0]) for t in tokens) != cs.raw):
        raise ValueError("literal at the source span changed")
    if new_raw == cs.raw:
        return text  # C permits a byte array initialized without a NUL.
    if cs.decl_size is not None and len(new_raw) + 1 > cs.decl_size:
        raise ValueError("replacement does not fit declared array")
    return text[:start] + c_literal(new_raw) + text[end:]


def patch_binary(data: bytearray, cs: CString, new_raw: bytes) -> None:
    """Overwrite a known slot in place. Keep interior segment offsets in new_raw."""
    start, size = cs.offset, cs.slot
    if start is None or size is None or not 0 <= start <= start + size <= len(data):
        raise ValueError("literal has no valid binary slot")
    if len(new_raw) + 1 > size:
        raise ValueError("replacement does not fit binary slot")
    data[start:start + size] = new_raw.ljust(size, b"\0")


def _review_text(cs: CString) -> str:
    """Keep operand bytes readable without interpreting them as text."""
    pieces = []
    start = 0
    for i, j in _game_units(cs.raw, cs._tag):
        if cs.raw[i] < 32 and cs.raw[i] not in (9, 10):
            pieces.append(game_text.decode(cs.raw[start:i]))
            pieces.append("{" + cs.raw[i:j].hex(" ").upper() + "}")
            start = j
    pieces.append(game_text.decode(cs.raw[start:]))
    return "".join(pieces)


def _selftest() -> None:
    from .disc import Disc

    from a2t.project import find_project

    project = find_project()
    cfg = json.loads(_source(project / "a2t.local.json"))["games"]["ep1"]
    root = Path(cfg["decomp"]).expanduser()
    if not root.is_absolute():
        root = project / root
    iso = Path(cfg["iso"]).expanduser()
    if not iso.is_absolute():
        iso = project / iso
    strings = scan_sources(str(root))
    if not strings:
        raise ValueError(f"No C literals found under {root / 'src'}")
    disc = Disc(str(iso))
    try:
        binaries = {name: disc.read_iso_file(name) for name in sorted(set(_BINARY.values()))}
    finally:
        disc.f.close()
    classify(strings)
    locate(strings, binaries)
    sources: dict[str, str] = {}
    changed = {name: bytearray(data) for name, data in binaries.items()}
    located = []
    for cs in strings:
        if cs.file not in sources:
            sources[cs.file] = _source(root / cs.file)
        source = sources[cs.file]
        if patch_source(source, cs, cs.raw) != source:
            raise AssertionError(f"source round trip: {cs.file}:{cs.line}")
        if cs.bin is None:
            continue
        located.append(cs)
        pos = 0
        for seg in segments(cs):
            if (seg.offset != pos or len(seg.raw) >= seg.slot
                    or cs.raw[seg.offset:seg.offset + seg.slot].ljust(seg.slot, b"\0")
                    != seg.raw.ljust(seg.slot, b"\0")):
                raise AssertionError(f"invalid segment: {cs.file}:{cs.line}")
            pos += seg.slot
        if pos != cs.slot:
            raise AssertionError(f"incomplete slot: {cs.file}:{cs.line}")
        patch_binary(changed[cs.bin], cs, cs.raw)
        at, end = cs.offset, cs.offset + cs.slot
        if changed[cs.bin][at:end] != binaries[cs.bin][at:end]:
            raise AssertionError(f"binary round trip: {cs.file}:{cs.line}")
    if not located or any(changed[name] != data for name, data in binaries.items()):
        raise AssertionError("no text located or a binary changed during round trip")
    visible = [cs for cs in strings if cs.visible]
    excluded = [cs for cs in strings if not cs.visible]
    counts = Counter(cs.kind for cs in visible)
    ambiguous = sum(cs._location.startswith("ambiguous") for cs in visible)
    not_located = len(visible) - len(located)
    print(f"Literals: {len(strings)}")
    print("Visible: " + str(len(visible)) + " (" + ", ".join(
        f"{kind}={count}" for kind, count in sorted(counts.items())) + ")")
    print(f"Located: {len(located)}, not located: {not_located} (ambiguous: {ambiguous})")
    review = project / "work" / "ep1" / "research" / "cstr_review.txt"
    review.parent.mkdir(parents=True, exist_ok=True)
    with review.open("w", encoding="utf-8") as out:
        print("VISIBLE", file=out)
        for cs in visible:
            location = f"{cs.bin}@0x{cs.offset:X}" if cs.bin else cs._location
            value = json.dumps(_review_text(cs), ensure_ascii=False)
            print(f"{cs.file}:{cs.line}\t{cs.symbol or '-'}\t{cs.slot or '-'}\t"
                  f"{cs.box}\t{location}\t{cs.reason}\t{value}", file=out)
        print("\nEXCLUDED SAMPLE", file=out)
        sample = random.Random(0).sample(excluded, min(300, len(excluded)))
        for cs in sorted(sample, key=lambda x: (x.file, x.line)):
            value = json.dumps(_review_text(cs), ensure_ascii=False)
            print(f"{cs.file}:{cs.line}\t{cs.symbol or '-'}\t{cs.kind}\t{cs.reason}\t{value}", file=out)
    print("Source, binary and segment checks passed. Review:", review.relative_to(project.parents[1]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true", required=True)
    parser.parse_args()
    _selftest()
