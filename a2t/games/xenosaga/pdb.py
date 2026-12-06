"""PDB volumes ("FL00"), the container of the .evt class volumes and .arc
resource volumes. See documentation/formats/scripts-and-archives.md#pdb-volumes.
"""
from __future__ import annotations

import struct

MAGIC = b"FL00"


def _cstr(data: bytes, off: int, n: int) -> str:
    return data[off:off + n].decode("latin-1")


def parse(data: bytes) -> list[tuple[str, list[tuple[str, bytes]]]]:
    if data[:4] != MAGIC:
        raise ValueError("not a PDB volume")
    _, ngroups, _size = struct.unpack_from("<HHI", data, 4)
    pos = 12
    groups = []
    for _ in range(ngroups):
        name_off, name_len, count = struct.unpack_from("<IHH", data, pos)
        pos += 8
        entries = []
        for _ in range(count):
            e_name, e_len, _u, d_off, d_len = struct.unpack_from("<IHHII", data, pos)
            pos += 16
            entries.append((_cstr(data, e_name, e_len), data[d_off:d_off + d_len]))
        groups.append((_cstr(data, name_off, name_len), entries))
    return groups


def build(groups: list[tuple[str, list[tuple[str, bytes]]]]) -> bytes:
    """Lays a volume out exactly like the originals: header, records, data
    items on 4-byte boundaries, name table on a 4-byte boundary, file ends
    after the last NUL."""
    nrec = sum(1 + len(e) for _, e in groups)
    table_size = 12 + sum(8 + 16 * len(e) for _, e in groups)
    assert table_size == 12 + 8 * len(groups) + 16 * (nrec - len(groups))
    data = bytearray()
    offsets = []
    pos = table_size
    for _, entries in groups:
        for _, blob in entries:
            pad = (-pos) % 4
            data += b"\0" * pad
            pos += pad
            offsets.append(pos)
            data += blob
            pos += len(blob)
    pad = (-pos) % 4
    data += b"\0" * pad
    pos += pad
    names = bytearray()
    name_offsets = []
    for gname, entries in groups:
        name_offsets.append(pos + len(names))
        names += gname.encode("latin-1") + b"\0"
        for ename, _ in entries:
            name_offsets.append(pos + len(names))
            names += ename.encode("latin-1") + b"\0"
    total = pos + len(names)
    out = bytearray(MAGIC + struct.pack("<HHI", 0, len(groups), total))
    ni = 0
    di = 0
    for gname, entries in groups:
        out += struct.pack("<IHH", name_offsets[ni], len(gname), len(entries))
        ni += 1
        for ename, blob in entries:
            out += struct.pack("<IHHII", name_offsets[ni], len(ename), 0, offsets[di], len(blob))
            ni += 1
            di += 1
    out += data + names
    assert len(out) == total
    return bytes(out)
