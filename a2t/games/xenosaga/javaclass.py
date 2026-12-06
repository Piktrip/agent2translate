"""Java class files (version 45.3) of the .evt volumes: constant pool
parsing and rewriting, and a light bytecode scan that finds where each string
literal goes (Window.print array, Menu.addItem, System.println ...).

Xenosaga's Utf8 constants carry a trailing NUL counted in their length (except
two empty literals). See documentation/formats/scripts-and-archives.md.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

T_UTF8, T_INT, T_FLOAT, T_LONG, T_DOUBLE = 1, 3, 4, 5, 6
T_CLASS, T_STRING, T_FIELD, T_METHOD, T_IMETHOD, T_NAT = 7, 8, 9, 10, 11, 12


@dataclass
class ClassFile:
    raw: bytes
    cp: list            # index -> (tag, value); value: bytes for utf8, tuple/int otherwise
    cp_end: int         # byte offset after the constant pool
    this_class: str = ""
    methods: list = field(default_factory=list)   # (name, code bytes)

    def utf8(self, i: int) -> bytes:
        tag, v = self.cp[i]
        assert tag == T_UTF8
        return v

    def text(self, i: int) -> str:
        return self.utf8(i).rstrip(b"\0").decode("latin-1")

    def class_name(self, i: int) -> str:
        return self.text(self.cp[i][1])

    def member(self, i: int) -> tuple[str, str, str]:
        tag, (ci, nti) = self.cp[i]
        n, d = self.cp[nti][1]
        return self.class_name(ci), self.text(n), self.text(d)


def parse(raw: bytes) -> ClassFile:
    if raw[:4] != b"\xCA\xFE\xBA\xBE":
        raise ValueError("not a class file")
    (count,) = struct.unpack_from(">H", raw, 8)
    pos = 10
    cp: list = [None] * max(count, 1)
    i = 1
    while i < count:
        tag = raw[pos]
        if tag == T_UTF8:
            (n,) = struct.unpack_from(">H", raw, pos + 1)
            cp[i] = (tag, raw[pos + 3:pos + 3 + n])
            pos += 3 + n
        elif tag in (T_INT, T_FLOAT):
            cp[i] = (tag, raw[pos + 1:pos + 5])
            pos += 5
        elif tag in (T_LONG, T_DOUBLE):
            cp[i] = (tag, raw[pos + 1:pos + 9])
            pos += 9
            i += 1
        elif tag in (T_CLASS, T_STRING):
            cp[i] = (tag, struct.unpack_from(">H", raw, pos + 1)[0])
            pos += 3
        elif tag in (T_FIELD, T_METHOD, T_IMETHOD, T_NAT):
            cp[i] = (tag, struct.unpack_from(">HH", raw, pos + 1))
            pos += 5
        else:
            raise ValueError(f"bad constant tag {tag} at {pos}")
        i += 1
    cf = ClassFile(raw, cp, pos)
    if count == 0 or len(raw) <= pos + 6:
        return cf
    _flags, this_i, _super = struct.unpack_from(">HHH", raw, pos)
    cf.this_class = cf.class_name(this_i)
    p = pos + 6
    (nif,) = struct.unpack_from(">H", raw, p)
    p += 2 + 2 * nif

    def skip_attrs(p):
        (na,) = struct.unpack_from(">H", raw, p)
        p += 2
        for _ in range(na):
            _n, ln = struct.unpack_from(">HI", raw, p)
            p += 6 + ln
        return p

    (nf,) = struct.unpack_from(">H", raw, p)
    p += 2
    for _ in range(nf):
        p = skip_attrs(p + 6)
    (nm,) = struct.unpack_from(">H", raw, p)
    p += 2
    for _ in range(nm):
        _acc, ni, _di = struct.unpack_from(">HHH", raw, p)
        p += 6
        (na,) = struct.unpack_from(">H", raw, p)
        p += 2
        code = b""
        for _ in range(na):
            an, ln = struct.unpack_from(">HI", raw, p)
            if cf.text(an) == "Code":
                (clen,) = struct.unpack_from(">I", raw, p + 10)
                code = raw[p + 14:p + 14 + clen]
            p += 6 + ln
        cf.methods.append((cf.text(ni), code))
    return cf


def rebuild(cf: ClassFile, new_utf8: dict[int, bytes]) -> bytes:
    """Returns the class with the given Utf8 constants replaced. Everything
    after the constant pool refers to constants by index, so it is copied."""
    if not new_utf8:
        return cf.raw
    out = bytearray(cf.raw[:10])
    i = 1
    count = len(cf.cp)
    while i < count:
        tag, v = cf.cp[i]
        if tag == T_UTF8:
            b = new_utf8.get(i, v)
            if len(b) > 0xFFFF:
                raise ValueError("Utf8 constant too long")
            out += bytes((tag,)) + struct.pack(">H", len(b)) + b
        elif tag in (T_INT, T_FLOAT, T_LONG, T_DOUBLE):
            out += bytes((tag,)) + v
            if tag in (T_LONG, T_DOUBLE):
                i += 1
        elif tag in (T_CLASS, T_STRING):
            out += bytes((tag,)) + struct.pack(">H", v)
        else:
            out += bytes((tag,)) + struct.pack(">HH", *v)
        i += 1
    out += cf.raw[cf.cp_end:]
    return bytes(out)


# ---- bytecode scan -------------------------------------------------------

_LEN = {}
for _op in range(256):
    _LEN[_op] = 1
for _op in (0x10, 0x12, 0x15, 0x16, 0x17, 0x18, 0x19, 0x36, 0x37, 0x38, 0x39, 0x3A, 0xA9, 0xBC):
    _LEN[_op] = 2
for _op in (0x11, 0x13, 0x14, 0x84, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xB8, 0xBB, 0xBD,
            0xC0, 0xC1, 0xC6, 0xC7) + tuple(range(0x99, 0xA9)):
    _LEN[_op] = 3
for _op in (0xB9, 0xC8, 0xC9):
    _LEN[_op] = 5
_LEN[0xC5] = 4

INVOKES = (0xB6, 0xB7, 0xB8, 0xB9)
AASTORE = 0x53
PUTFIELD, PUTSTATIC = 0xB5, 0xB3


def instructions(code: bytes):
    pc = 0
    n = len(code)
    while pc < n:
        op = code[pc]
        if op == 0xAA:   # tableswitch
            p = (pc + 4) & ~3
            lo, hi = struct.unpack_from(">ii", code, p + 4)
            ln = p + 12 + 4 * (hi - lo + 1) - pc
        elif op == 0xAB:  # lookupswitch
            p = (pc + 4) & ~3
            (npairs,) = struct.unpack_from(">i", code, p + 4)
            ln = p + 8 + 8 * npairs - pc
        elif op == 0xC4:  # wide
            ln = 6 if code[pc + 1] == 0x84 else 4
        else:
            ln = _LEN[op]
        yield pc, op, code[pc:pc + ln]
        pc += ln


@dataclass
class StringUse:
    utf8_index: int
    method: str
    sink: str              # "array:<field>", "call:<Class.method>", "field:<name>", "?"
    array_slot: int = -1   # element index when stored into an array
    order: int = 0         # running order of the ldc in the class


def string_uses(cf: ClassFile) -> list[StringUse]:
    """For every ldc of a String constant: where the value goes. An array
    store is followed to the putfield that stores the array."""
    uses = []
    order = 0
    for mname, code in cf.methods:
        if not code:
            continue
        ins = list(instructions(code))
        pending_array: list[StringUse] = []
        last_int = None
        for k, (pc, op, b) in enumerate(ins):
            if 0x02 <= op <= 0x08:
                last_int = op - 0x03
            elif op == 0x10:
                last_int = b[1]
            elif op == 0x11:
                last_int = struct.unpack(">h", b[1:3])[0]
            if op in (0x12, 0x13):
                idx = b[1] if op == 0x12 else struct.unpack(">H", b[1:3])[0]
                tag, v = cf.cp[idx]
                if tag != T_STRING:
                    continue
                slot = last_int if k and ins[k - 1][1] in tuple(range(0x02, 0x09)) + (0x10, 0x11) else -1
                sink = "?"
                for pc2, op2, b2 in ins[k + 1:k + 40]:
                    if op2 == AASTORE:
                        sink = "array"
                        break
                    if op2 in INVOKES:
                        c, m, _d = cf.member(struct.unpack(">H", b2[1:3])[0])
                        sink = f"call:{c.split('/')[-1]}.{m}"
                        break
                    if op2 in (PUTFIELD, PUTSTATIC):
                        sink = f"field:{cf.member(struct.unpack('>H', b2[1:3])[0])[1]}"
                        break
                    if op2 in (0xAC, 0xB0, 0xB1, 0xA7, 0xC8) or 0x99 <= op2 <= 0xA6:
                        break
                u = StringUse(v, mname, sink, slot, order)
                order += 1
                uses.append(u)
                if sink == "array":
                    pending_array.append(u)
            elif op in (PUTFIELD, PUTSTATIC) and pending_array:
                fname = cf.member(struct.unpack(">H", b[1:3])[0])[1]
                for u in pending_array:
                    u.sink = f"array:{fname}"
                pending_array = []
            elif op in INVOKES and pending_array:
                c, m, _d = cf.member(struct.unpack(">H", b[1:3])[0])
                for u in pending_array:
                    u.sink = f"array>call:{c.split('/')[-1]}.{m}"
                pending_array = []
    return uses
