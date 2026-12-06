"""Language packs: a translation as data that anyone may share.

A pack holds no bytes of the game. The player's own disc supplies them; the
pack only says how to turn the original files into the translated ones:

    <pack>/
      language.json   what the pack is: game, disc, language, authors, and the
                      list of files with sizes and CRC32 of original and result
      strings.json    program texts (menus, items, battle) for ports that
                      compile the program: one entry per place in the program,
                      found by source file + symbol (or function) + offset,
                      with the translated text and its bytes in the game's
                      encoding
      movies.json     translated movie subtitle cues for the PC overlay, if any
      files/...bps    one BPS patch per changed archive file (scripts, U.M.N.)
      ps2/...bps      patches for the PS2 program files (SLUS, overlays), for
                      tools that build a disc image for PCSX2 or real hardware
      font/...txt     glyphs the project drew itself (e.g. ß), already in the
                      font patches; listed in language.json "glyphs" for ports
                      that draw text themselves

BPS patches copy every byte that already exists in the original from the
player's file (a2t/bps.py makes sure of that); what the patch itself stores is
the new text and the bytes around it that had to change (lengths, offsets).
`a2t pack` checks this for every patch and refuses to write a pack that
carries a run of original bytes.

Glyphs a language needs and the font lacks (e.g. ß) are drawn by the project
(font_patches with "glyphs"): those pixels are ours and go into the pack. A
font patch that copies a glyph from another disc ("donor") is game data: the
pack never contains it and lists it as an instruction ("font_patches") for
the tool that applies the pack.

Format version 1. Adding a language needs no code: translations, glossary
targets and a style guide in the project, then `a2t pack --lang <code>`.
"""
from __future__ import annotations



LICENSE_URLS = {
    "CC-BY-SA-4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
}

def _license_text(authors, license_id) -> str:
    if not authors and not license_id:
        return ""
    lines = ["", "AUTHORS / URHEBER: " + (", ".join(authors) if authors else "-")]
    if license_id:
        lines += ["LICENSE / LIZENZ: " + license_id + " (the translation only / nur die Übersetzung;",
                  "the game, its original text and its trademarks belong to their owners)"]
        if license_id in LICENSE_URLS:
            lines.append(LICENSE_URLS[license_id])
    return "\n".join(lines) + "\n"

NOTICE_SHORT = ("No game data: this pack holds only the translation and instructions for changing "
                "the original files. The game's own bytes come from the player's own disc.")

NOTICE_README = """{title}: {name} ({lang}) language pack, version {version}
Made with agent2translate (a2t pack) for disc {disc}.

NO GAME DATA
This pack contains no data from the game: no original text, graphics, sound,
program files or disc bytes. It holds only the translation and instructions
(BPS patches) for changing the original files. Every byte of the game comes
from your own, legally obtained disc when the launcher or a2t applies the pack.
Share the pack, never the files made from it: those contain game data.

KEINE SPIELDATEN
Dieses Paket enthält keine Daten aus dem Spiel: keinen Originaltext, keine
Grafiken, keinen Ton, keine Programmdateien und keine Bytes von der Disc. Es
enthält nur die Übersetzung und Anweisungen (BPS-Patches), wie die Original-
dateien geändert werden. Jedes Byte des Spiels kommt beim Anwenden aus deiner
eigenen, legal erworbenen Disc. Teile das Paket, nie die daraus gebauten
Dateien: die enthalten Spieldaten.

Use: put this folder into ~/.local/share/xenosaga-pc/lang/ or into a lang/
folder next to the AppImage, then choose the language in the launcher.
"""

import datetime as dt
import json
import zlib
from collections import Counter
from pathlib import Path

from . import bps

FORMAT = "a2t-langpack"
FORMAT_VERSION = 1
# A literal run of this length that also occurs in the original file counts as
# copied game data (shorter runs are lengths, offsets, single characters).
MAX_SHARED_LITERAL = 8


def _crc(b: bytes) -> int:
    return zlib.crc32(b) & 0xFFFFFFFF


def _rel(path: str) -> str:
    """Archive path (scene\\ST0010.evt) or iso:NAME -> path inside the pack."""
    if path.startswith("iso:"):
        return "ps2/" + path[4:] + ".bps"
    return "files/" + path.replace("\\", "/") + ".bps"


def _shared_literals(source: bytes, patch: bytes) -> list[tuple[int, int]]:
    """Literal runs of the patch that contain MAX_SHARED_LITERAL+ bytes of the source."""
    bad = []
    n = MAX_SHARED_LITERAL
    for off, lit in bps.literals(patch):
        if len(lit) < n:
            continue
        for i in range(len(lit) - n + 1):
            if source.find(lit[i:i + n]) >= 0:
                bad.append((off + i, len(lit)))
                break
    return bad


def build_pack(prj, game: str, lang: str, enc: dict[str, bytes], out: Path,
               skipped: int = 0, log=print) -> dict:
    """Writes the pack for one game and language into out (a folder).
    enc: unit id -> encoded translation (only lines without errors)."""
    pl = prj.plugin(game)
    cat = prj.catalog(game)
    lc = prj.lang_cfg(lang)
    gcfg = prj.cfg["games"][game]
    files = pl.build(cat, enc, log=lambda *a: None)

    # glyphs from other discs stay out of the pack: instructions instead
    font_patches = []
    donor_fonts = set()
    for p in gcfg.get("font_patches", []):
        if p.get("donor", "").endswith("_iso"):
            donor_fonts |= {"font0.tex", "font1.tex"}
            font_patches.append({
                "char": p["char"], "escape": p["escape"],
                "targets": ["font0.tex", "font1.tex"],
                "donor": {"disc": p["donor"].removesuffix("_iso"), "glyph": p["glyph"],
                          "files": {"font0.tex": "font0.us", "font1.tex": "font1.us"}},
                "restyle": "font1: grey 2 -> 3; font0: widen strokes 1 px right, "
                           "grey 1 -> 2, 2 -> 3, right metric +1",
                "note": p.get("note", ""),
            })
    for name in donor_fonts:
        files.pop(name, None)

    out.mkdir(parents=True, exist_ok=True)
    # our own glyphs: in the font patches already, and as files for ports that draw text
    glyphs = []
    for p in gcfg.get("font_patches", []):
        if p.get("glyphs"):
            g = {"char": p["char"], "escape": p["escape"], "files": {}}
            for face, rel in sorted(p["glyphs"].items()):
                dst = out / "font" / Path(rel).name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((prj.root / rel).read_bytes())
                g["files"][face] = "font/" + Path(rel).name
            glyphs.append(g)
    entries, problems = [], []
    lit_total = 0
    for path in sorted(files):
        target = files[path]
        source = pl.disc.read_iso_file(path[4:]) if path.startswith("iso:") else pl.disc.read(path)
        patch = bps.encode(source, target, metadata=path.encode())
        if bps.apply(source, patch) != target:
            problems.append(f"{path}: the patch does not reproduce the file")
            continue
        bad = _shared_literals(source, patch)
        if bad:
            problems.append(f"{path}: {len(bad)} literal runs hold original bytes "
                            f"(first at target offset {bad[0][0]:#x})")
            continue
        st = bps.stats(patch)
        lit_total += st["target_read_bytes"]
        rel = _rel(path)
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(patch)
        entries.append({
            "path": path[4:] if path.startswith("iso:") else path,
            "kind": "program" if path.startswith("iso:") else "archive",
            "patch": rel,
            "source_size": len(source), "source_crc32": f"{_crc(source):08x}",
            "target_size": len(target), "target_crc32": f"{_crc(target):08x}",
            "new_bytes": st["target_read_bytes"],
        })
    if problems:
        raise SystemExit("pack not written, it would carry game data or is broken:\n  "
                         + "\n  ".join(problems))

    # program texts for compiled ports
    tr = prj.translations(lang, game)
    strings = []
    for u in cat["units"]:
        b = enc.get(u["id"])
        if b is None or u.get("src") != "cstr":
            continue
        orig = pl.encode(u["source"])
        if b == orig:
            continue            # kept as in the original: nothing to carry
        for o in u["occurrences"]:
            strings.append({
                "id": u["id"],
                "file": o["file"], "symbol": o["symbol"], "function": o["function"],
                "seg_offset": o["seg_offset"], "slot": o["slot"],
                "bin": o["bin"], "offset": o["offset"],
                "source_crc32": f"{_crc(orig):08x}",
                "text": tr[u["id"]]["text"],
                "data": b.hex(),
            })
    (out / "strings.json").write_text(json.dumps(
        {"format": FORMAT, "encoding": f"{game} game text (hex bytes, no terminator)",
         "strings": strings}, ensure_ascii=False, indent=1) + "\n")

    movie_count = 0
    if write_movie_pack := getattr(pl, "write_movie_pack", None):
        movie_count = write_movie_pack(cat, enc, tr, out / "movies.json")

    status = Counter(tr[uid].get("status", "draft") for uid in enc if uid in tr)
    manifest = {
        "format": FORMAT, "format_version": FORMAT_VERSION,
        "game": game, "title": gcfg.get("title", game), "disc": gcfg.get("disc"),
        "lang": lang, "name": lc.get("name", lang),
        "authors": lc.get("authors", []),
        "version": dt.date.today().isoformat(),
        "units": {"translated": len(enc), "skipped_errors": skipped,
                  "total": len(cat["units"]), "status": dict(status)},
        "files": [e for e in entries if e["kind"] == "archive"],
        "programs": [e for e in entries if e["kind"] == "program"],
        "strings": {"file": "strings.json", "count": len(strings)},
        "glyphs": glyphs,
        "font_patches": font_patches,
    }
    if movie_count:
        manifest["movies"] = {"file": "movies.json", "count": movie_count}
    if lc.get("license"):
        manifest["license"] = lc["license"]
    manifest["notice"] = NOTICE_SHORT
    (out / "language.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n")
    (out / "README.txt").write_text(NOTICE_README.format(
        title=manifest["title"], name=manifest["name"], lang=lang, disc=manifest["disc"] or "?",
        version=manifest["version"])
        + _license_text(manifest.get("authors"), manifest.get("license")))
    log(f"{out}: {len(manifest['files'])} archive files, {len(manifest['programs'])} program "
        f"files, {len(strings)} program strings, {lit_total} new bytes in the patches"
        + (f", {movie_count} movie subtitle cues" if movie_count else "")
        + (f", {len(font_patches)} font patch instructions" if font_patches else ""))
    return manifest


def read_pack(pack: Path) -> dict:
    m = json.loads((pack / "language.json").read_text())
    if m.get("format") != FORMAT:
        raise SystemExit(f"{pack}: not an a2t language pack")
    if m.get("format_version", 0) > FORMAT_VERSION:
        raise SystemExit(f"{pack}: format version {m['format_version']}, this a2t reads "
                         f"up to {FORMAT_VERSION}")
    return m


def apply_pack(pl, pack: Path, programs: bool = True) -> dict[str, bytes]:
    """Reference applier: the translated files from the player's disc and the
    pack, as build() returns them (archive path / iso:NAME -> bytes). Font
    patch instructions are carried out when the plugin has the donor disc."""
    m = read_pack(pack)
    out = {}
    for e in m["files"] + (m["programs"] if programs else []):
        prog = e["kind"] == "program"
        source = pl.disc.read_iso_file(e["path"]) if prog else pl.disc.read(e["path"])
        if len(source) != e["source_size"] or f"{_crc(source):08x}" != e["source_crc32"]:
            raise SystemExit(f"{e['path']}: the disc's file differs from the one the pack "
                             f"was made for (wrong disc or version?)")
        out[("iso:" if prog else "") + e["path"]] = bps.apply(source, (pack / e["patch"]).read_bytes())
    if m.get("font_patches"):
        fonts = pl.font_files()
        if fonts:
            out.update(fonts)
        else:
            print("note: the pack's font patches need the donor disc (a2t.local.json); "
                  "fonts left unchanged")
    return out
