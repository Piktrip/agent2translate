"""Read and write beat/byuu BPS1 binary patches.

A BPS patch contains sizes and metadata, a stream of four copy/literal
actions, and three little-endian CRC32s. Its base-128 integers use a
continuation bias. The encoder never puts a byte in a literal if it is
covered by a target window of min_match bytes that occurs in the source.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from pathlib import Path
import random
import struct
from time import perf_counter
from typing import NamedTuple
from zlib import crc32


_SOURCE_READ, _TARGET_READ, _SOURCE_COPY, _TARGET_COPY = range(4)
_ACTION_NAMES = ("source_read", "target_read", "source_copy", "target_copy")
_FOOTER = struct.Struct("<III")
_U32 = struct.Struct("<I")
_COMMON_LIMIT = 64


def _put_varint(out: bytearray, value: int) -> None:
    while value >= 128:
        out.append(value & 127)
        value = (value >> 7) - 1
    out.append(value | 128)


def _get_varint(data: bytes, pos: int, end: int) -> tuple[int, int]:
    value, shift = 0, 0
    while pos < end:
        byte = data[pos]
        pos += 1
        value += (byte & 127) << shift
        if byte & 128:
            return value, pos
        shift += 7
        value += 1 << shift
        if shift >= 70:
            raise ValueError("BPS varint is too large")
    raise ValueError("truncated BPS varint")


class _Header(NamedTuple):
    source_size: int
    target_size: int
    metadata: bytes
    source_crc: int
    target_crc: int


def _header(patch: bytes) -> tuple[_Header, int, int]:
    if not patch.startswith(b"BPS1"):
        raise ValueError("invalid BPS header: expected BPS1")
    if len(patch) < 4 + 3 + _FOOTER.size:
        raise ValueError("truncated BPS patch")
    end = len(patch) - _FOOTER.size
    source_size, pos = _get_varint(patch, 4, end)
    target_size, pos = _get_varint(patch, pos, end)
    metadata_size, pos = _get_varint(patch, pos, end)
    start = pos + metadata_size
    if start > end:
        raise ValueError("truncated BPS metadata")
    source_crc, target_crc, _ = _FOOTER.unpack_from(patch, end)
    return _Header(source_size, target_size, patch[pos:start], source_crc, target_crc), start, end


def read_header(patch: bytes) -> dict[str, int | bytes]:
    """Return sizes, raw metadata, and the advertised source and target CRCs."""
    header, _, _ = _header(patch)
    return header._asdict()


def _actions(
    patch: bytes, header: _Header, pos: int, end: int
) -> Iterator[tuple[int, int, int]]:
    """Yield (action, length, absolute input offset) after checking bounds."""
    written = source_relative = target_relative = 0
    while written < header.target_size:
        value, pos = _get_varint(patch, pos, end)
        action, length = value & 3, (value >> 2) + 1
        if written + length > header.target_size:
            raise ValueError("BPS action exceeds target size")
        if action == _SOURCE_READ:
            offset = written
            if offset + length > header.source_size:
                raise ValueError("BPS SourceRead is outside the source")
        elif action == _TARGET_READ:
            offset = pos
            pos += length
            if pos > end:
                raise ValueError("truncated BPS TargetRead literal")
        else:
            value, pos = _get_varint(patch, pos, end)
            delta = -(value >> 1) if value & 1 else value >> 1
            if action == _SOURCE_COPY:
                offset = source_relative + delta
                source_relative = offset + length
                if offset < 0 or source_relative > header.source_size:
                    raise ValueError("BPS SourceCopy is outside the source")
            else:
                offset = target_relative + delta
                target_relative = offset + length
                if not 0 <= offset < written:
                    raise ValueError("BPS TargetCopy starts outside the written target")
        yield action, length, offset
        written += length
    if pos != end:
        raise ValueError("unexpected data after BPS actions")


def apply(source: bytes, patch: bytes) -> bytes:
    """Apply a BPS patch, verifying all three CRCs."""
    header, pos, end = _header(patch)
    patch_crc = _U32.unpack_from(patch, end + 8)[0]
    if crc32(memoryview(patch)[:-4]) != patch_crc:
        raise ValueError("patch CRC mismatch: corrupt patch")
    if crc32(source) != header.source_crc:
        raise ValueError("source CRC mismatch: wrong source file")
    if len(source) != header.source_size:
        raise ValueError("source size mismatch: wrong source file")

    target = bytearray()
    for action, length, offset in _actions(patch, header, pos, end):
        if action == _TARGET_READ:
            target.extend(patch[offset:offset + length])
        elif action == _TARGET_COPY:
            chunk = target[offset:offset + length]
            if len(chunk) == length:
                target.extend(chunk)
            else:
                # The read cursor can advance into bytes this action just wrote.
                repeats, tail = divmod(length, len(chunk))
                target.extend(chunk * repeats)
                target.extend(chunk[:tail])
        else:
            target.extend(source[offset:offset + length])
    if crc32(target) != header.target_crc:
        raise ValueError("target CRC mismatch: corrupt output")
    return bytes(target)


def stats(patch: bytes) -> dict[str, int]:
    """Return run counts and output byte totals for each action."""
    header, pos, end = _header(patch)
    counts, sizes = [0] * 4, [0] * 4
    for action, length, _ in _actions(patch, header, pos, end):
        counts[action] += 1
        sizes[action] += length
    return {
        f"{name}_{suffix}": values[action]
        for action, name in enumerate(_ACTION_NAMES)
        for suffix, values in (("count", counts), ("bytes", sizes))
    }


def literals(patch: bytes) -> list[tuple[int, bytes]]:
    """Return each literal run as (target offset, raw bytes)."""
    header, pos, end = _header(patch)
    runs = []
    written = 0
    for action, length, offset in _actions(patch, header, pos, end):
        if action == _TARGET_READ:
            runs.append((written, patch[offset:offset + length]))
        written += length
    return runs


def _index(source: bytes, width: int) -> dict[bytes, int | list[int]]:
    # Most windows occur just once. For very common windows keep the first
    # position (complemented) and let bytes.find search for longer prefixes.
    index: dict[bytes, int | list[int]] = {}
    for offset in range(len(source) - width + 1):
        key = source[offset:offset + width]
        entry = index.get(key)
        if entry is None:
            index[key] = offset
        elif isinstance(entry, list):
            if len(entry) == _COMMON_LIMIT:
                index[key] = ~entry[0]
            else:
                entry.append(offset)
        elif entry >= 0:
            index[key] = [entry, offset]
    return index


def _extend(
    find: Callable[[bytes], int], target: bytes, pos: int,
    length: int, offset: int, limit: int,
) -> tuple[int, int]:
    """Extend a known match with exponential probes, then binary search."""
    if length == limit:
        return length, offset
    step = 1
    while True:
        probe = min(length + step, limit)
        found = find(target[pos:pos + probe])
        if found < 0:
            break
        length, offset = probe, found
        if length == limit:
            return length, offset
        step *= 2

    hi = probe
    while hi - length > 1:
        probe = (length + hi) // 2
        found = find(target[pos:pos + probe])
        if found < 0:
            hi = probe
        else:
            length, offset = probe, found
    return length, offset


def encode(
    source: bytes, target: bytes, metadata: bytes = b"", min_match: int = 6
) -> bytes:
    """Encode greedy source matches, preferring SourceRead on ties."""
    if min_match < 1:
        raise ValueError("min_match must be at least 1")
    out = bytearray(b"BPS1")
    for value in (len(source), len(target), len(metadata)):
        _put_varint(out, value)
    out.extend(metadata)

    ns, nt = len(source), len(target)
    index: dict[bytes, int | list[int]] | None = None

    def extend_at(pos: int, length: int, offset: int) -> tuple[int, int]:
        def find(prefix: bytes) -> int:
            return offset if source.startswith(prefix, offset) else -1

        return _extend(find, target, pos, length, offset, min(ns - offset, nt - pos))

    def match_at(pos: int) -> tuple[int, int]:
        nonlocal index
        if min(ns, nt - pos) < min_match:
            return 0, 0
        key = target[pos:pos + min_match]
        if source.startswith(key, pos):
            length, best = extend_at(pos, min_match, pos)
            if length == nt - pos:
                return length, best
        else:
            length, best = 0, 0
        if index is None:
            index = _index(source, min_match)
        entry = index.get(key)
        if entry is None:
            return length, best
        limit = min(ns, nt - pos)
        if isinstance(entry, int):
            if entry < 0:
                if not length:
                    length, best = min_match, ~entry
                return _extend(source.find, target, pos, length, best, limit)
            candidates = (entry,)
        else:
            candidates = entry
        for offset in candidates:
            if length == limit:
                break
            if not length:
                length, best = extend_at(pos, min_match, offset)
            elif offset + length < ns and source.startswith(
                target[pos:pos + length + 1], offset
            ):
                length, best = extend_at(pos, length + 1, offset)
        return length, best

    def overlap_at(pos: int) -> tuple[int, int]:
        # A match beginning just before this action boundary may still cover
        # bytes after it. Use its suffix even when it is shorter than min_match.
        if index is None:
            return 0, 0
        first = max(0, pos - min_match + 1)
        last = min(pos - 1, nt - min_match)
        for start in range(last, first - 1, -1):
            end = start + min_match
            entry = index.get(target[start:end])
            if entry is not None:
                if source.startswith(target[pos:end], pos):
                    return end - pos, pos
                if isinstance(entry, list):
                    offset = entry[0]
                else:
                    offset = entry if entry >= 0 else ~entry
                return end - pos, offset + pos - start
        return 0, 0

    if source == target:
        if nt:
            _put_varint(out, (nt - 1) << 2)
    else:
        pos = relative = 0
        while pos < nt:
            length, offset = match_at(pos)
            if not length:
                length, offset = overlap_at(pos)
            if not length:
                start = pos
                pos += 1
                while pos < nt:
                    length, offset = match_at(pos)
                    if length:
                        break
                    pos += 1
                _put_varint(out, ((pos - start - 1) << 2) | _TARGET_READ)
                out.extend(target[start:pos])
                if not length:
                    break
            if offset == pos:
                _put_varint(out, ((length - 1) << 2) | _SOURCE_READ)
            else:
                _put_varint(out, ((length - 1) << 2) | _SOURCE_COPY)
                delta = offset - relative
                _put_varint(out, (abs(delta) << 1) | (delta < 0))
                relative = offset + length
            pos += length

    out.extend(struct.pack("<II", crc32(source), crc32(target)))
    out.extend(_U32.pack(crc32(out)))
    return bytes(out)


def selftest() -> None:
    """Exercise interoperability, literal coverage, and representative timings."""
    rng = random.Random(0xB501)
    started = perf_counter()

    def roundtrip(
        name: str, source: bytes, target: bytes, min_match: int = 6,
    ) -> bytes:
        start = perf_counter()
        patch = encode(source, target, b"\x00test\xff", min_match)
        encoded = perf_counter()
        assert apply(source, patch) == target, name
        applied = perf_counter()
        assert read_header(patch) == dict(
            source_size=len(source), target_size=len(target), metadata=b"\x00test\xff",
            source_crc=crc32(source), target_crc=crc32(target),
        ), name
        breakdown = stats(patch)
        runs = literals(patch)
        assert sum(breakdown[f"{action}_bytes"] for action in _ACTION_NAMES) == len(target), name
        assert breakdown["target_read_count"] == len(runs), name
        assert breakdown["target_read_bytes"] == sum(len(data) for _, data in runs), name
        for offset, data in runs:
            assert target[offset:offset + len(data)] == data, name
            assert len(data) < 16 or data not in source, name
        if name:
            print(f"{name}: encode {encoded - start:.3f}s, apply {applied - encoded:.3f}s"
                  f" ({len(patch):,} patch bytes, {breakdown['target_read_bytes']:,} literals)")
        return patch

    for value, expected in (
        (0, b"\x80"), (127, b"\xff"), (128, b"\x00\x80"),
        (255, b"\x7f\x80"), (256, b"\x00\x81"),
        (16511, b"\x7f\xff"), (16512, b"\x00\x00\x80"),
    ):
        result = bytearray()
        _put_varint(result, value)
        assert result == expected
        assert _get_varint(expected, 0, len(expected)) == (value, len(expected))

    # Hand-written stream independent of the encoder. It includes a negative
    # delta on each copy cursor and a TargetCopy that reads its own output.
    source = b"abcdef"
    target = b"abXYef" + b"bc" + b"bcbcb" + b"b" + b"X"
    body = (b"BPS1\x86\x8f\x80\x84\x85XY\x84\x86\x82"
            b"\x93\x8c\x82\x85\x83\x93")
    body += struct.pack("<II", crc32(source), crc32(target))
    reference = body + _U32.pack(crc32(body))
    assert apply(source, reference) == target
    assert literals(reference) == [(2, b"XY")]
    assert stats(reference) == dict(
        source_read_count=2, source_read_bytes=4, target_read_count=1,
        target_read_bytes=2, source_copy_count=2, source_copy_bytes=3,
        target_copy_count=2, target_copy_bytes=6,
    )

    def expect_error(source: bytes, patch: bytes, message: str) -> None:
        try:
            apply(source, patch)
        except ValueError as exc:
            assert message in str(exc), exc
        else:
            raise AssertionError(f"expected {message}")

    expect_error(b"wrong", reference, "source CRC mismatch: wrong source file")
    expect_error(source, reference[:-1] + bytes([reference[-1] ^ 1]), "patch CRC mismatch")
    bad_target = body[:-4] + _U32.pack(crc32(target) ^ 1)
    expect_error(source, bad_target + _U32.pack(crc32(bad_target)), "target CRC mismatch")

    roundtrip("empty source and target", b"", b"")
    roundtrip("empty source", b"", b"new text")
    roundtrip("empty target", b"old text", b"")
    data = rng.randbytes(8192)
    assert stats(roundtrip("identical files", data, data))["source_read_bytes"] == len(data)
    roundtrip("independent random data", data, rng.randbytes(4096))
    roundtrip("deletion", data, data[:812] + data[1600:])
    moved = roundtrip("shifted blocks", data, data[4096:] + data[:4096])
    assert stats(moved)["source_copy_bytes"] == len(data)
    inserted = b"Some newly translated text."
    patch = roundtrip("insertion", data, data[:512] + inserted + data[512:])
    assert stats(patch)["target_read_bytes"] <= len(inserted) + 2
    overlap = roundtrip("overlapping source windows", b"ABCDEF#BCDEFG", b"ABCDEFG!")
    assert literals(overlap) == [(7, b"!")]
    common = roundtrip("common source window", b"abcabc#" * 80 + b"abcabcLONGER", b"abcabcLONGER")
    assert stats(common)["source_copy_bytes"] == 12

    # Check every literal byte against all matching windows, including windows
    # that overlap a literal boundary or whose suffix is shorter than min_match.
    for _ in range(250):
        source = bytes(rng.randrange(4) for _ in range(rng.randrange(80)))
        target = bytes(rng.randrange(4) for _ in range(rng.randrange(80)))
        width = rng.randrange(1, 10)
        patch = roundtrip("", source, target, width)
        covered = set()
        for start in range(len(target) - width + 1):
            if target[start:start + width] in source:
                covered.update(range(start, start + width))
        for start, data in literals(patch):
            assert covered.isdisjoint(range(start, start + len(data)))

    data = rng.randbytes(300 * 1024)
    parts = []
    inserted_bytes = 0
    for start in range(0, len(data), 1024):
        new = rng.randbytes(rng.randrange(10, 40))
        parts.extend((data[start:start + 220], new, data[start + 245:start + 1024]))
        inserted_bytes += len(new)
    patch = roundtrip("300 KiB, 300 variable-length edits", data, b"".join(parts))
    assert stats(patch)["target_read_bytes"] <= inserted_bytes + 2

    data = rng.randbytes(3 * 1024 * 1024)
    edited = bytearray(data)
    for start in range(1024, len(data) - 48, 8192):
        edited[start:start + 48] = rng.randbytes(48)
    roundtrip("3 MiB, 384 in-place overwrites", data, bytes(edited))
    print(f"Selftest passed in {perf_counter() - started:.3f}s")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Create, apply, or inspect BPS1 patches.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, inputs in (("diff", ("src", "dst", "out")),
                         ("apply", ("src", "patch", "out")),
                         ("info", ("patch",)), ("selftest", ())):
        command = commands.add_parser(name)
        for arg in inputs:
            command.add_argument(arg, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "diff":
            args.out.write_bytes(encode(args.src.read_bytes(), args.dst.read_bytes()))
        elif args.command == "apply":
            args.out.write_bytes(apply(args.src.read_bytes(), args.patch.read_bytes()))
        elif args.command == "info":
            patch = args.patch.read_bytes()
            for key, value in (read_header(patch) | stats(patch)).items():
                display = f"{value:08x}" if key.endswith("_crc") else str(value)
                print(f"{key}: {display}")
        else:
            selftest()
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
