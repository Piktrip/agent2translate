"""Reads Xenosaga disc images: ISO 9660 (both layers of the dual-layer DVD)
and the game's own archive directories (XENOSAGA.n0).

Same logic as launcher/disc.c of xenosaga-trilogy-port and xglCdGetFilePosSub
in the decomp (src/main/xgl_cd.c). See the decomp's
documentation/architecture/files-and-resources.md.
"""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass

SECTOR = 2048


@dataclass
class IsoFile:
    name: str
    lba: int          # absolute sector in the image
    size: int
    layer: int


@dataclass
class ArcFile:
    path: str          # e.g. "scene\\ST0010.evt" (relative to data\)
    group: str         # "00", "10", "20"
    base_lba: int      # absolute sector of XENOSAGA.n0
    offset: int        # sectors from base_lba
    stored: int        # bytes on disc
    unpacked: int | None
    record_pos: int    # byte position of the file record in the directory
    name_len: int      # bytes of the name inside the record

    @property
    def packed(self) -> bool:
        return self.unpacked is not None

    @property
    def abs_lba(self) -> int:
        return self.base_lba + self.offset


class Disc:
    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "rb")
        pvd = self._read(16 * SECTOR, SECTOR)
        if pvd[1:6] != b"CD001":
            raise ValueError(f"{path}: not an ISO 9660 image")
        self.volume_size = struct.unpack_from("<I", pvd, 80)[0]
        self.layers = [(0, struct.unpack_from("<I", pvd, 158)[0],
                        struct.unpack_from("<I", pvd, 166)[0])]
        p1 = self._read(self.volume_size * SECTOR, SECTOR)
        if len(p1) == SECTOR and p1[1:6] == b"CD001":
            base = self.volume_size - 16
            self.layers.append((base, struct.unpack_from("<I", p1, 158)[0],
                                struct.unpack_from("<I", p1, 166)[0]))
        self.root_files: list[IsoFile] = []
        for li, (base, root, size) in enumerate(self.layers):
            for name, lba, sz, is_dir in self._records(base, root, size):
                if not is_dir:
                    self.root_files.append(IsoFile(name, base + lba, sz, li))
        self.archives: dict[str, tuple[IsoFile, bytes]] = {}
        self.files: dict[str, ArcFile] = {}
        for f in self.root_files:
            n = f.name.upper()
            if n.startswith("XENOSAGA.") and n.endswith("0") and f.size < (8 << 20):
                table = self._read(f.lba * SECTOR, f.size)
                group = n.split(".")[1]
                self.archives[group] = (f, table)
                for af in walk_directory(table, group, f.lba):
                    # first group wins, like the game's lookup order
                    self.files.setdefault(af.path.lower(), af)

    def _read(self, offset: int, n: int) -> bytes:
        self.f.seek(offset)
        return self.f.read(n)

    def _records(self, base, lba, size):
        data = self._read((base + lba) * SECTOR, size)
        pos = 0
        while pos < size:
            ln = data[pos]
            if ln == 0:
                pos = (pos // SECTOR + 1) * SECTOR
                continue
            if pos + ln > size or ln < 34:
                break
            nl = data[pos + 32]
            if not (nl == 1 and data[pos + 33] in (0, 1)):
                name = data[pos + 33:pos + 33 + nl].decode("latin-1").split(";")[0]
                rlba = struct.unpack_from("<I", data, pos + 2)[0]
                rsize = struct.unpack_from("<I", data, pos + 10)[0]
                yield name, rlba, rsize, bool(data[pos + 25] & 2)
            pos += ln

    def iso_file(self, name: str) -> IsoFile:
        for f in self.root_files:
            if f.name.upper() == name.upper():
                return f
        raise KeyError(name)

    def read_iso_file(self, name: str) -> bytes:
        f = self.iso_file(name)
        return self._read(f.lba * SECTOR, f.size)

    def find(self, path: str) -> ArcFile:
        key = path.replace("/", "\\").lower()
        if key.startswith("data\\"):
            key = key[5:]
        return self.files[key]

    def read(self, path: str) -> bytes:
        af = self.find(path)
        data = self._read(af.abs_lba * SECTOR, af.stored)
        if af.packed:
            raise NotImplementedError(f"{path} is ARX-packed")
        return data

    def list(self, suffix: str = "") -> list[ArcFile]:
        return [f for f in self.files.values() if f.path.lower().endswith(suffix.lower())]


def walk_directory(t: bytes, group: str, base_lba: int):
    """Yields ArcFile records of one archive directory."""
    dirs = [""]
    depth = 0
    i = 1
    n = len(t)
    while i < n and t[i]:
        fl = t[i]
        ln = fl & 0x3F
        if ln < 1 or i + ln > n:
            break
        if fl & 0x80:
            depth = max(0, depth - t[i + 1])
            name = t[i + 2:i + ln].decode("latin-1")
            del dirs[depth + 1:]
            dirs.append(dirs[depth] + name + "\\")
            depth += 1
            i += ln
        else:
            name = t[i + 1:i + ln].decode("latin-1")
            r = i + ln
            off = t[r] | t[r + 1] << 8 | t[r + 2] << 16
            stored = struct.unpack_from("<I", t, r + 3)[0]
            unpacked = None
            if fl & 0x40:
                unpacked = t[r + 7] | t[r + 8] << 8 | t[r + 9] << 16
            yield ArcFile(dirs[depth] + name, group, base_lba, off, stored, unpacked, i, ln - 1)
            i += ln + 7 + (3 if fl & 0x40 else 0)


def patch_iso(src_iso: str, dst_iso: str, replacements: dict[str, bytes], log=print) -> None:
    """Writes a copy of src_iso in which the given archive files are replaced.

    A replacement that fits into the sectors of the original file is written in
    place. A larger one is appended at the end of the image and its directory
    record is pointed there (the 3-byte sector offset counts from XENOSAGA.n0
    and reaches 32 GiB, so the end of the image is always reachable). Only
    unpacked files are supported.

    Keys starting with "iso:" name files of the ISO 9660 root (e.g.
    "iso:SLUS_204.69"): they are overwritten in place and must keep their size.
    """
    import shutil

    disc = Disc(src_iso)
    if os.path.abspath(src_iso) != os.path.abspath(dst_iso):
        log(f"copying {src_iso} -> {dst_iso} ...")
        shutil.copyfile(src_iso, dst_iso)
    end = os.path.getsize(dst_iso)
    end_sector = (end + SECTOR - 1) // SECTOR
    tables = {g: bytearray(t) for g, (_, t) in disc.archives.items()}
    with open(dst_iso, "r+b") as out:
        for key, data in sorted(replacements.items()):
            if not key.startswith("iso:"):
                continue
            f = disc.iso_file(key[4:])
            if len(data) != f.size:
                raise ValueError(f"{key}: {len(data)} bytes, the file on the disc has {f.size}")
            out.seek(f.lba * SECTOR)
            out.write(data)
            log(f"  {key[4:]}: patched in place")
        for path, data in sorted(replacements.items()):
            if path.startswith("iso:"):
                continue
            af = disc.find(path)
            if af.packed:
                raise NotImplementedError(f"{path}: packed files cannot be replaced yet")
            old_sectors = (af.stored + SECTOR - 1) // SECTOR
            new_sectors = (len(data) + SECTOR - 1) // SECTOR
            padded = data + b"\0" * (new_sectors * SECTOR - len(data))
            if new_sectors <= old_sectors:
                lba = af.abs_lba
                where = "in place"
            else:
                lba = end_sector
                end_sector += new_sectors
                where = "appended"
            out.seek(lba * SECTOR)
            out.write(padded)
            rel = lba - af.base_lba
            if rel >= 1 << 24:
                raise ValueError(f"{path}: sector offset out of range")
            t = tables[af.group]
            r = af.record_pos + 1 + af.name_len
            t[r:r + 3] = bytes((rel & 0xFF, rel >> 8 & 0xFF, rel >> 16 & 0xFF))
            t[r + 3:r + 7] = struct.pack("<I", len(data))
            log(f"  {path}: {af.stored} -> {len(data)} bytes ({where})")
        for g, t in tables.items():
            f, _ = disc.archives[g]
            out.seek(f.lba * SECTOR)
            out.write(bytes(t))
        out.seek(0, 2)
        size = out.tell()
        if size % SECTOR:
            out.write(b"\0" * (SECTOR - size % SECTOR))


def _expand(old: str, rec: bytes) -> str:
    """Episode II name compression: count 0 = full NUL-terminated name;
    otherwise copy (count & 15) bytes, starting ((count >> 4) + 1)
    characters before the end of the old name; the rest of the old name stays."""
    c = rec[0]
    if c == 0:
        return rec[1:].split(b"\0")[0].decode("latin-1")
    n = c & 15
    start = max(0, len(old) - ((c >> 4) + 1))
    new = old[:start] + rec[1:1 + n].decode("latin-1") + old[start + n:]
    return new.split("\0")[0]


def walk_directory_v2(t: bytes, group: str, base_lba: int):
    """Archive directory of Episode II (front-coded names), per the
    xsg-ii-decomp documentation (architecture/files-and-resources.md)."""
    dirs = [""]          # dirs[d] = path prefix at depth d
    names = {}           # last name seen at each depth (dirs) / for files
    depth = 0
    last_file = ""
    i = 1
    n = len(t)
    while i < n and t[i]:
        fl = t[i]
        ln = fl & 0x3F
        if ln < 1 or i + ln > n:
            break
        if fl & 0x80:
            depth = max(0, depth - t[i + 1])
            name = _expand(names.get(depth, ""), t[i + 2:i + ln])
            names[depth] = name
            del dirs[depth + 1:]
            dirs.append(dirs[depth] + name + "\\")
            depth += 1
            i += ln
        else:
            last_file = _expand(last_file, t[i + 1:i + ln])
            r = i + ln
            off = t[r] | t[r + 1] << 8 | t[r + 2] << 16
            stored = struct.unpack_from("<I", t, r + 3)[0]
            unpacked = None
            if fl & 0x40:
                unpacked = t[r + 7] | t[r + 8] << 8 | t[r + 9] << 16
            yield ArcFile(dirs[depth] + last_file, group, base_lba, off, stored, unpacked, i, ln - 1)
            i += ln + 7 + (3 if fl & 0x40 else 0)
