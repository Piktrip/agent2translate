"""Episode I battle scripts and their unpacked copies in field scene archives."""
from __future__ import annotations

import re
import struct
from collections import defaultdict
from dataclasses import dataclass

SLOT = 0x4000  # ov01/data_unit_org_get.c: dataThinkDataSet copies this much to thinkBuf
PATH = re.compile(r"yamamoto\\think\\think\d{3}\.bin", re.I)
SCENE = re.compile(r"scene\\cf\d+\.a", re.I)

# The retail think VM, ov01/cmd.c (cmdTbl). Camera opcodes live in separate
# stage files, not in these scripts. None here means a special decoder below.
_WORDS = {
    0: 0, 1: 1, 2: 1, 3: 0, 4: 4, 5: None, 6: None, 7: 2, 8: 1, 9: 1,
    **dict.fromkeys(range(10, 18), 2), 18: 1, 19: 1, 20: 2, 21: 1, 22: 1,
    23: 3, 24: 3, 25: 1, 26: None, 27: 2, 28: 0, 29: 0,
    32: 2, 33: None, 34: 0, 35: 0, 36: 0, 37: 3, 38: 2, 39: 3, 40: 3,
    41: 3, 42: 4, 43: 2, 44: 3, 45: 2, 46: 2, 47: 2, 48: 4, 49: 3,
    50: 1, 51: 2, 81: 1, 82: 1, 83: 0, 84: 0, 85: 0, 86: 0, 87: 1,
    88: 4, 89: 2, 90: 1, 91: 1, 92: 1, 93: 1, 94: 1, 95: 4, 96: 4,
    97: 3, 98: 2,
}


@dataclass(frozen=True)
class Message:
    pc: int
    raw: bytes
    next_pc: int
    timer: int
    group: str


def _u16(data: bytes, pos: int) -> int:
    if pos < 0 or pos + 2 > len(data):
        raise ValueError(f"think operand outside file at {pos:#x}")
    return struct.unpack_from("<H", data, pos)[0]


def messages(data: bytes) -> list[Message]:
    """Follow set/spawn script pointers and the reachable control flow, not
    printable byte runs. Each MSG is one inline C string (newlines and icon/
    wait-key commands included), padded to 2 bytes, then one timer operand.
    PRINT has the same inline string layout but is debug output, not dialogue.
    """
    if len(data) > SLOT:
        raise ValueError(f"think file has {len(data)} bytes, thinkBuf holds {SLOT}")
    sets = _u16(data, 0)
    roots = []
    set_no = 0
    while spawn := _u16(data, sets):
        for i, label in enumerate(("init", "turn start", "turn end")):
            roots.append((_u16(data, sets + 4 + 2 * i), f"Set {set_no} · {label}"))
        while enemy := _u16(data, spawn):
            for i, label in enumerate(("attack", "damage")):
                roots.append((_u16(data, spawn + 4 + 2 * i),
                              f"Set {set_no} · enemy {enemy} · {label}"))
            spawn += 8
        sets += 10
        set_no += 1

    visited = set()
    result = []
    incoming = defaultdict(set)
    callbacks = {}
    pending = [(root, group, None) for root, group in reversed(roots) if root]
    while True:
        while pending:
            pc, group, previous = pending.pop()
            if previous is not None:
                incoming[pc].add(previous)
            if pc in visited:
                continue
            if pc & 1:
                raise ValueError(f"unaligned think instruction at {pc:#x}")
            visited.add(pc)
            op = _u16(data, pc)
            if op not in _WORDS:
                raise ValueError(f"unsupported think opcode {op} at {pc:#x}")
            pos = pc + 2
            successors = []
            if op in (26, 33):
                end = data.index(b"\0", pos)
                after = (end + 2) & ~1
                if op == 33:
                    result.append(Message(pc, data[pos:end], after + 2, _u16(data, after), group))
                    after += 2
            elif op in (5, 6):
                count = _u16(data, pos + 2)
                if count >= 0x4000:
                    raise ValueError(f"dynamic think jump table size at {pc:#x}")
                after = pos + 4 + 2 * count
                successors.extend(_target(data, j) for j in range(pos + 4, after, 2))
            else:
                after = pos + 2 * _WORDS[op]
                if after > len(data):
                    raise ValueError(f"truncated think instruction at {pc:#x}")
                if op == 48 and _u16(data, after - 2) & 0x8000:
                    callbacks[pc] = (group, _u16(data, after - 2))
                elif op in (1, 2, 4, 48):
                    successors.append(_target(data, after - 2))
            if op not in (0, 1, 3, 5):
                successors.append(after)
            pending.extend((target, group, pc) for target in successors)
        # Two retail ATKTBL_SEARCH routines take their predicate from a
        # register. Each caller sets that register immediately before GOSUB.
        # Find these literal assignments on the incoming control-flow graph.
        for pc, (group, reg) in callbacks.items():
            targets = _callback_targets(data, incoming, pc, reg)
            if not targets:
                raise ValueError(f"unresolved think callback at {pc:#x}")
            pending.extend((target, group, pc) for target in sorted(targets - visited))
        if not pending:
            break
    return sorted(result, key=lambda msg: msg.pc)


def _target(data: bytes, pos: int) -> int:
    target = _u16(data, pos)
    if target >= SLOT or target & 1:
        raise ValueError(f"not a direct, aligned think jump at {pos:#x}: {target:#x}")
    return target


def _callback_targets(data, incoming, pc, reg):
    seen, targets = set(), set()
    todo = [pc]
    while todo:
        op = todo.pop()
        if op in seen:
            continue
        seen.add(op)
        for prev in incoming[op]:
            if _u16(data, prev) == 7 and _u16(data, prev + 4) < SLOT:
                if _u16(data, prev + 2) == reg:
                    targets.add(_target(data, prev + 4))
                    continue
            todo.append(prev)
    return targets


def rebuild(data: bytes, replacements: dict[int, bytes]) -> bytes:
    """Keep the original instruction slot when possible. Otherwise use a GO
    to a relocated MSG followed by GO back. No existing code, spawn pointer
    or data table moves, including tables addressed through VM registers.
    """
    if not replacements:
        return data
    by_pc = {m.pc: m for m in messages(data)}
    out = bytearray(data)
    for pc, raw in sorted(replacements.items()):
        msg = by_pc[pc]
        if raw == msg.raw:
            continue
        if b"\0" in raw:
            raise ValueError("think message contains an embedded NUL")
        operand = raw + b"\0" * (2 - len(raw) % 2)
        spare = msg.next_pc - (pc + 4) - len(operand)
        if not spare:
            out[pc + 2:msg.next_pc - 2] = operand
            continue
        if spare >= 4:
            # Shorter message with room for an inline GO over the leftover
            # operand, so no additional bytes are allocated.
            inline = operand + struct.pack("<HHH", msg.timer, 1, msg.next_pc)
            out[pc + 2:pc + 2 + len(inline)] = inline
            continue
        if len(out) & 1:
            out.append(0)
        if len(out) + len(operand) + 8 > SLOT:
            raise ValueError(f"relocated think script needs {len(out) + len(operand) + 8} "
                             f"bytes, thinkBuf holds {SLOT}")
        struct.pack_into("<HH", out, pc, 1, len(out))
        out += struct.pack("<H", 33) + operand + struct.pack("<HHH", msg.timer, 1, msg.next_pc)
    return bytes(out)


def scene_entries(data: bytes) -> tuple[int, list[tuple[int, int]]]:
    """res_get_path.c: next_arc_size uses a u32 end table relative to the
    aligned data base, and returns each raw entry's 64-byte padded size."""
    header, = struct.unpack_from("<I", data)
    base = (header + 0x40) & ~0x3F
    if header % 4 or base > len(data):
        raise ValueError("invalid scene archive header")
    bounds = [base] + [base + x for x, in struct.iter_unpack("<I", data[4:4 + header])]
    entries = list(zip(bounds, bounds[1:]))
    if bounds[-1] != len(data) or any(b < a or b % 64 for a, b in entries):
        raise ValueError("invalid scene archive end table")
    return base, entries


def pad_entry(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 64)


def scene_copies(disc, sources: dict[str, bytes], log) -> dict[bytes, list[tuple[str, int]]]:
    """There are no entry names. Match the exact sector-independent raw
    bytes plus the archive's zero padding, including aliases of think files."""
    needles = {pad_entry(raw) for raw in sources.values()}
    sizes = {len(raw) for raw in needles}
    copies = defaultdict(list)
    for af in disc.list(".a"):
        if not SCENE.fullmatch(af.path):
            continue
        if af.packed:
            log(f"  think: skipped ARX-packed {af.path}")
            continue
        archive = disc.read(af.path)
        _, entries = scene_entries(archive)
        for i, (start, end) in enumerate(entries):
            if end - start in sizes:
                entry = archive[start:end]
                if entry in needles and not entry.startswith(b"ARX\0"):
                    copies[entry].append((af.path, i))
    return copies


def rebuild_scene(data: bytes, replacements: dict[int, bytes]) -> bytes:
    """Replace raw entries only. GameResource(Pre)Load locates the archive
    at the top of RAM from the current file size, not a fixed archive slot."""
    base, entries = scene_entries(data)
    if set(replacements) - set(range(len(entries))):
        raise ValueError("replacement outside scene archive end table")
    out = bytearray(data[:base])
    for i, (start, end) in enumerate(entries):
        if i in replacements:
            if data[start:start + 4] == b"ARX\0":
                raise ValueError("cannot replace an ARX-packed scene entry")
            if len(replacements[i]) > SLOT:
                raise ValueError("scene think entry exceeds thinkBuf")
            out += pad_entry(replacements[i])
        else:
            out += data[start:end]
        struct.pack_into("<I", out, 4 + i * 4, len(out) - base)
    return bytes(out)
