"""agent2translate game plugin for the Xenosaga PS2 games (Episode I first).

Text sources ("src" of a unit):
  * evt:  scene and stage scripts (.evt Java class volumes): dialogue, menus, queries
  * cstr: texts compiled into SLUS_204.69 / OVxx.OVL, found through the decomp's
          C sources (cstr.py); patched in place in the binaries (fixed byte
          budget per array) and optionally in a C source tree (build_sources)
  * umn:  U.M.N. files: mail and database pages (.uml) with their header lists,
          the manzai dialogues (eventNN.txt) and the Plug-in texts (umn.py)
  * think: battle messages in the AI VM and its field scene archive copies
  * dat: event items, Segment Address, casino and Xeno Card tables
  * movie: burned-in movie captions, replaced by an overlay in the PC port
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from . import disc as discmod
from . import javaclass as J
from . import moviesubs
from . import pdb
from . import tables
from . import text as T
from . import think

SCRIPT_SLOT = 0x2D000            # scriptDB class image buffer (SCRIPT_init)
LIBRARY_SLOT = 0x8000            # system.evt / base.evt buffers

BOXES = {
    "cf": {"limit": 436, "lines": 3, "line_bytes": 0xC0,
           "desc": "Field talk window (460 px wide, text area 436 px). Text types out and "
                   "wraps automatically at spaces; after 3 lines the player must press a "
                   "button to scroll. Keep the line count of the original if you can."},
    "scene": {"limit": 480, "lines": 3, "line_bytes": 0xC0,
              "desc": "Event subtitle window (480 px), lines centred, 3 lines per page. "
                      "Line breaks are written by hand (\\n); every line must fit, or the "
                      "engine wraps it and the page overflows."},
    "movie": {"limit": 480, "lines": 2,
              "desc": "Burned-in movie subtitles. The PC port centres each row (font1) "
                      "without wrapping. Use at most two manual rows (\\n), 480 px each. "
                      "duration_seconds gives the shortest display time if the cue repeats."},
    "menu": {"limit": 420, "lines": 0, "line_bytes": 0xC0, "soft": True,
             "desc": "Script menu item. Each line (\\n) is a separate item: keep the same "
                     "number of lines. The menu grows with its text, keep it short."},
    "query": {"limit": 420, "lines": 3, "line_bytes": 0xC0, "soft": True,
              "desc": "Question above a script menu, at most 3 lines."},
    "label": {"limit": 300, "lines": 1, "line_bytes": 0x80, "soft": True,
              "desc": "Speaker name in the window caption. Use the glossary name."},
    # program texts (cstr): the hard limit is the byte budget of the array
    # ("max_bytes" of the unit); the pixel limit is a guide derived from the
    # original's width, because each menu has its own window.
    "ui": {"limit": 440, "lines": 0, "soft": True,
           "desc": "Program text (menu, help line, prompt, message) compiled into the game. "
                   "Hard limit: the byte budget (max_bytes; umlauts and other escapes take 3 "
                   "bytes). Keep the width close to the original: the window does not grow. "
                   "Keep {..} control codes and %d/%s placeholders exactly."},
    "name": {"limit": 300, "lines": 0, "soft": True,
             "desc": "Name of an item, skill, ether, enemy or character in the program's "
                     "tables. Hard limit: max_bytes (umlauts take 3 bytes). Use the glossary; "
                     "lists show these in narrow columns, keep them short."},
    "battle_name": {"limit": 160, "lines": 1, "soft": True,
                    "desc": "Unit name in battle, drawn with the battle bitmap font: 10 px per "
                            "character, at most 16 characters, only A-Z a-z 0-9 space and a few "
                            "symbols (. ' / -; no umlauts: write ae oe ue ss)."},
    "tag": {"limit": 300, "lines": 1, "soft": True,
            "desc": "Label drawn with the menu's sprite tag font (column heads, window titles, "
                    "small labels such as Price, Total, Speed). Only A-Z a-z 0-9 space : / . - "
                    "(no umlauts, no ß: write ae oe ue ss or choose another word). A leading "
                    "{01} means right-aligned: keep it. Keep the length close to the original, "
                    "the label sits in a fixed layout. Hard limit: max_bytes."},
    # U.M.N. (umn)
    "uml_subject": {"limit": 400, "lines": 1, "soft": True,
                    "desc": "Mail subject (U.M.N.). Also shown in the mail list; copied into a "
                            "64-byte field, so at most 54 bytes."},
    "uml_sender": {"limit": 400, "lines": 1, "soft": True,
                   "desc": "Mail sender (U.M.N.), at most 55 bytes."},
    "uml_title": {"limit": 474, "lines": 1, "soft": True,
                  "desc": "Title of a database page (U.M.N.). The build sorts the keyword list "
                          "by the translated titles (A-Z index bar)."},
    "uml_body": {"limit": 474, "lines": 0,
                 "desc": "Paragraph of a U.M.N. mail or database page. No automatic wrapping: "
                         "break lines by hand (\\n); every line must fit the page width. Mail "
                         "bodies are drawn in fixed 10-pixel boxes (each character 10 px), so "
                         "frames of box-drawing characters must keep their column count (47 boxes of "
                         "10 px per line; full-width characters take 2)."},
    "event": {"limit": 480, "lines": 3,
              "desc": "Comic dialogue of Shion and the procurator in the U.M.N. "
                      "{1F} ends a page (wait for a button); keep the page structure."},
    "plugin_name": {"limit": 300, "lines": 1, "soft": True,
                    "desc": "Name of a U.M.N. Plug-in, at most 31 bytes."},
    "plugin_desc": {"limit": 440, "lines": 2, "soft": True,
                    "desc": "Plug-in description: two lines separated by \\n, at most 95 bytes."},
    # eMessage (font1): default wrap is 480 px, even in narrower windows.
    "think_page": {"limit": 462, "lines": 4, "wrap": 480, "emessage": True,
                   "desc": "Battle message, 468 × 112 window with 3 px inset and 24 px line pitch. "
                           "{1E..} is a 20 px icon and {1F} is a page break. Keep both."},
    "think_timed": {"limit": 480, "lines": 0, "wrap": 480, "emessage": True,
                    "desc": "Timed battle message. Its height follows the manual lines. Keep the "
                            "original line count so the text is readable before the window closes."},
    "key_item_name": {"limit": 208, "lines": 1, "manual": True,
                      "desc": "Key-item name in the 224 px list. Shares 128 bytes with its description."},
    "key_item_desc": {"limit": 480, "lines": 2, "wrap": 480, "emessage": True,
                      "desc": "Item info panel, two visible lines. The 128-byte record includes the "
                              "name, the description and both terminators."},
    "segment_name": {"limit": 233, "lines": 1, "emessage": True,
                     "desc": "Segment item name, 247 px window with 7 px insets."},
    "segment_location": {"limit": 233, "lines": 2, "emessage": True,
                         "desc": "Segment location, 247 px window. Keep the manual line breaks."},
    "segment_desc": {"limit": 480, "lines": 1, "wrap": 480, "emessage": True,
                     "desc": "Segment info bar, one visible line. The menu copies it into 128 bytes."},
    # xglFontPrint (font1); use screen space from the print position as a
    # guide when a minigame does not set a dedicated horizontal clip.
    "casino_name": {"limit": 272, "lines": 1, "manual": True,
                    "desc": "Casino exchange list, one row per prize, at most 39 bytes."},
    "casino_desc": {"limit": 480, "lines": 2, "manual": True, "wrap": 500,
                    "desc": "Casino prize info, up to 79 bytes. xglFontPrint starts at x=32, y=310, "
                            "wraps at 500 px of text and advances 12 px per line."},
    "casino_offer": {"limit": 252, "lines": 1, "manual": True,
                     "desc": "Coin exchange list, 24 px pitch, at most 27 bytes."},
    "card_name": {"limit": 140, "lines": 1, "manual": True,
                  "desc": "Card name in the narrowest 14-character hand list. At most 28 stored bytes."},
    "card_caption": {"limit": 464, "lines": 0, "manual": True,
                     "desc": "Card caption at x=24, y=312, 10 px line pitch. Keep the manual line breaks "
                             "where they fit. Width is a screen-space guide."},
    "card_desc": {"limit": 464, "lines": 0, "manual": True,
                  "desc": "Fallback card description. Not populated on the Episode I retail disc."},
}

ROOT_BINARIES = ("SLUS_204.69", "OV01.OVL", "OV02.OVL", "OV10.OVL", "OV11.OVL", "OV12.OVL")

# Calls that take identifiers (resources, methods, motions, cameras): never text.
IDENT_SINKS = re.compile(
    r"call:(Chr|Unit|Thread|PlayControl|Runtime|STool|SCE\w*|ST\w*)\.(start|create|setTarget|"
    r"loadCamera|loadarc|loadResource|mpeg2|loadMotion|load\w*|play\w*|setMotion\w*|"
    r"talkto|touch\w*)$|call:Chr\.talkto|field:FolderName|call:StringBuffer|call:System\.println")
TEXT_SINKS = re.compile(
    r"^(array|array:.*|array>call:.*|call:Window\.print|call:Menu\.(addItem|setItem)|"
    r"call:Menu\.addQuery\w*|call:\w+\.\w*(MSG|msg|Msg|print|Print)\w*)$")
IDENT_RE = re.compile(r"^[A-Za-z0-9_./\\-]+$")


def _is_visible_text(raw: bytes) -> bool:
    s = raw.decode("latin-1")
    plain = T.strip_tags(s)
    if any(b >= 0x80 for b in raw.replace(b"\xa1\xa6", b"")):
        if not T.has_only_evt_euc(raw) or not re.search(r"[A-Za-z]{2,}", plain):
            return False                   # Japanese/debug, not English with symbols
    if any(n == "label" and a.strip() for n, a in T.tags(s)):
        return True                        # speaker name
    if not re.search(r"[A-Za-z]", plain):
        return bool(plain.strip()) and not T.TAG_RE.search(raw.decode("latin-1"))
    if " " not in plain and IDENT_RE.match(plain) and (
            "_" in plain or re.search(r"\.\w{2,3}$", plain) or re.search(r"[a-z]\d", plain)):
        return False                       # looks like an identifier
    return True


def _kind_and_box(raw: bytes, sinks: set[str], filename: str) -> tuple[str, str]:
    s = raw.decode("latin-1")
    t = T.tags(s)
    if t and all(n == "label" for n, _ in t) and not T.strip_tags(s).strip():
        return "speaker", "label"
    if any("Menu.addItem" in x or "Menu.setItem" in x for x in sinks):
        return "menu", "menu"
    if any("Menu.addQuery" in x for x in sinks):
        return "query", "query"
    base = filename.split("\\")[-1].upper()
    return "dialogue", ("scene" if base.startswith("SCE") else "cf")


def unit_id(game: str, raw: bytes) -> str:
    return f"{game}-" + hashlib.sha1(raw).hexdigest()[:10]


class XenosagaPlugin:
    name = "xenosaga"
    boxes = BOXES

    def __init__(self, game: str, cfg: dict, local: dict):
        self.game = game
        self.cfg = cfg
        self.iso = local.get("iso")
        self.local = local
        self.patches = cfg.get("font_patches", [])
        self._disc = None
        self._fonts = {}
        self._font_files = None
        self.root = Path(".")       # project folder, set by Project.plugin()

    # -- disc and fonts --------------------------------------------------------
    @property
    def disc(self) -> discmod.Disc:
        if self._disc is None:
            if not self.iso:
                raise SystemExit(f"{self.game}: no disc image set (a2t.local.json: games.{self.game}.iso)")
            self._disc = discmod.Disc(self.iso)
        return self._disc

    def font_files(self) -> dict[str, bytes]:
        """font0.tex / font1.tex with the configured glyph patches, or {} when
        there are none. A patch draws its glyph either from the project's own
        glyph files ("glyphs": {"font0": "glyphs/x-font0.txt", ...}, our own
        pixels, may go into a language pack) or from another disc ("donor":
        "ep2_iso", game data: only on the user's machine, never in a pack)."""
        if self._font_files is not None:
            return self._font_files
        self._font_files = {}
        if not self.patches:
            return self._font_files
        from . import fontpatch
        donors = {}
        files = {f"font{w}.tex": self.disc.read(f"font{w}.tex") for w in (0, 1)}
        changed = False
        for p in self.patches:
            esc = int(p["escape"], 16)
            if p.get("glyphs"):
                for w in (0, 1):
                    rows, metrics = fontpatch.load_glyph(self.root / p["glyphs"][f"font{w}"])
                    files[f"font{w}.tex"] = fontpatch.put_glyph(files[f"font{w}.tex"], rows, metrics, esc)
            else:
                iso = self.local.get(p["donor"])
                if not iso:
                    print(f"note: font patch {p['char']!r} skipped, a2t.local.json has no "
                          f"games.{self.game}.{p['donor']}", file=sys.stderr)
                    continue
                for w in (0, 1):
                    key = (iso, w)
                    if key not in donors:
                        donors[key] = fontpatch.read_ep2_font(iso, w)
                    name = f"font{w}.tex"
                    files[name] = fontpatch.patch_font(files[name], donors[key], w, p["glyph"], esc)
            changed = True
            T.CHAR_ESCAPES[p["char"]] = esc
            T.ESCAPE_CHARS[esc] = p["char"]
        if changed:
            self._font_files = files
        return self._font_files

    def font(self, which: int = 1) -> T.Font:
        if which not in self._fonts:
            ff = self.font_files()
            name = f"font{which}.tex"
            self._fonts[which] = T.Font(ff[name] if name in ff else self.disc.read(name))
        return self._fonts[which]

    # -- extraction ---------------------------------------------------------------
    def extract(self, log=print) -> dict:
        """Collects the text units of every source. Units with the same bytes in
        the same source are merged (one translation, several occurrences)."""
        self._units: dict[tuple, dict] = {}
        self._order = 0
        self._prev = None
        files: dict[str, dict] = {}
        sources = self.cfg.get("sources", ["evt", "cstr", "umn", "think", "dat"])
        if "evt" in sources:
            self._extract_evt(files, log)
        if "cstr" in sources:
            self._extract_cstr(files, log)
        if "umn" in sources:
            self._extract_umn(files, log)
        if "think" in sources:
            self._extract_think(files, log)
        if "dat" in sources:
            self._extract_tables(files, log)
        units = self._units
        by_id = {u["id"]: u for u in units.values()}
        for u in units.values():
            if u["prev"] and u["prev"] in by_id and "next" not in by_id[u["prev"]]:
                by_id[u["prev"]]["next"] = u["id"]
        for u in units.values():
            u.setdefault("next", None)
            seen, occ = set(), []
            for o in u["occurrences"]:
                k = json.dumps(o, sort_keys=True)
                if k not in seen:
                    seen.add(k)
                    occ.append(o)
            u["occurrences"] = occ
            u["source_lines"] = len(self.fit(u["source"], u["box"], unit=u)["lines"])
        ordered = sorted(units.values(), key=lambda u: u["order"])
        if "movie" in sources:
            ordered.extend(self._extract_movies(log))
        by_src = defaultdict(int)
        for u in ordered:
            by_src[u["src"]] += 1
        log(f"{self.game}: {len(ordered)} unique text units (" +
            ", ".join(f"{k} {v}" for k, v in sorted(by_src.items())) + ")")
        return {"game": self.game, "plugin": self.name, "boxes": BOXES, "files": files,
                "units": ordered}

    def _add(self, src: str, raw: bytes, occ, *, kind: str, box: str, file: str,
             speaker=None, group=None, bucket=None, extra=None, key_extra=()) -> dict:
        """Adds one occurrence of a text, creating the unit on first sight."""
        key = (src, raw) + tuple(key_extra)
        ent = self._units.get(key)
        if ent is None:
            prefix = {"evt": "", "cstr": "c", "umn": "u", "think": "t", "dat": "d"}[src]
            h = hashlib.sha1(raw + repr(key_extra).encode() if key_extra else raw).hexdigest()[:10]
            ent = self._units[key] = {
                "id": f"{self.game}-{prefix}{h}", "src": src, "source": T.decode(raw),
                "kind": kind, "box": box, "order": self._order, "file": file,
                "speaker": speaker, "group": group, "prev": self._prev, "occurrences": [],
            }
            if bucket:
                ent["bucket"] = bucket
            if extra:
                ent.update(extra)
            self._order += 1
        else:
            if box == "cf" and ent["box"] == "scene":
                ent["box"] = "cf"               # strictest box wins
            if box == "think_page" and ent["box"] == "think_timed":
                ent["box"] = "think_page"
            if extra and "max_bytes" in extra:
                ent["max_bytes"] = min(ent.get("max_bytes", 1 << 30), extra["max_bytes"])
        ent["occurrences"].append(occ)
        self._prev = ent["id"]
        return ent

    def _extract_evt(self, files: dict, log) -> None:
        d = self.disc
        evts = sorted(d.list(".evt"), key=lambda f: (f.group, f.offset))
        skipped = defaultdict(int)
        n0 = len(self._units)
        for af in evts:
            raw = d.read(af.path)
            slot = LIBRARY_SLOT if "\\" not in af.path else SCRIPT_SLOT
            files[af.path] = {"size": len(raw), "max_size": slot, "group": af.group}
            for gname, entries in pdb.parse(raw):
                for ename, blob in entries:
                    if len(blob) <= 24:
                        continue
                    cf = J.parse(blob)
                    uses = J.string_uses(cf)
                    by_const = defaultdict(set)
                    for u in uses:
                        by_const[u.utf8_index].add(u.sink)
                    seq = []
                    for u in uses:
                        sinks = by_const[u.utf8_index]
                        rawtxt = cf.utf8(u.utf8_index).rstrip(b"\0")
                        if not rawtxt:
                            continue
                        text_like = [s for s in sinks if TEXT_SINKS.match(s)]
                        ident_like = [s for s in sinks if IDENT_SINKS.search(s)]
                        if not text_like or ident_like:
                            skipped["not a text sink"] += 1
                            continue
                        if not _is_visible_text(rawtxt):
                            skipped["debug/identifier/control"] += 1
                            continue
                        seq.append((u, rawtxt))
                    speaker = None
                    cur_group = None
                    for u, rawtxt in seq:
                        grp = u.sink if u.sink.startswith("array") else None
                        if grp != cur_group:
                            speaker = None      # a new speech array starts
                            cur_group = grp
                        kind, box = _kind_and_box(rawtxt, by_const[u.utf8_index], af.path)
                        if kind == "speaker":
                            m = re.search(r"label\(([^)]*)\)", rawtxt.decode("latin-1"))
                            speaker = T.decode(m.group(1).encode("latin-1")) if m else None
                        self._add("evt", rawtxt, [af.path, f"{gname}/{ename}", u.utf8_index],
                                  kind=kind, box=box, file=af.path,
                                  speaker=speaker if kind != "speaker" else None,
                                  group=u.sink.split(":", 1)[-1] if u.sink.startswith("array") else None,
                                  extra=({"euc": euc} if (euc := T.euc_preferences(rawtxt)) else None))
        log(f"  evt: {len(self._units) - n0} units from {len(evts)} script volumes")
        for k, v in skipped.items():
            log(f"    skipped {v} literal uses: {k}")

    def _extract_cstr(self, files: dict, log) -> None:
        """Program texts: literals of the decomp's C sources, located in the
        retail binaries. Needs games.<game>.decomp in a2t.local.json."""
        dd = self.local.get("decomp")
        if not dd:
            log("  cstr: skipped (a2t.local.json has no games.%s.decomp)" % self.game)
            return
        from . import cstr as C
        strings = C.scan_sources(dd)
        C.classify(strings, self.cfg.get("cstr"))
        vis = [cs for cs in strings if cs.visible]
        tags = C.tag_symbols()
        bins = {name: self.disc.read_iso_file(name) for name in ROOT_BINARIES}
        C.locate(vis, bins)
        for name, data in bins.items():
            files["iso:" + name] = {"size": len(data), "max_size": len(data), "group": "iso"}
        n0 = len(self._units)
        missing = 0
        for cs in vis:
            if cs.bin is None:
                missing += 1
                continue
            base = cs.file.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            for k, seg in enumerate(C.segments(cs)):
                if not re.search(rb"[A-Za-z]{2}", seg.raw):
                    continue
                occ = {"src": "cstr", "file": cs.file, "symbol": cs.symbol, "line": cs.line,
                       "function": cs.function, "seg": k, "seg_offset": seg.offset,
                       "bin": cs.bin, "offset": cs.offset + seg.offset, "slot": seg.slot}
                src_px = max(T.measure(seg.raw, self.font(1)) or [0])
                is_tag = ((cs.file, cs.symbol) in tags if cs.symbol
                          else (cs.file, cs.function, cs.raw) in tags)
                ent = self._add("cstr", seg.raw, occ, kind=cs.kind,
                                box="tag" if is_tag else (cs.box or "ui"),
                                file=cs.file, group=cs.symbol, bucket="c_" + base,
                                extra={"max_bytes": seg.slot - 1, "source_px": src_px})
                ent["source_px"] = max(ent.get("source_px", 0), src_px)
                if is_tag:
                    ent["box"] = "tag"
                    ent["source"] = tag_decode(seg.raw)
        log(f"  cstr: {len(self._units) - n0} units from {len(vis)} visible literals "
            f"({missing} not found in the retail binaries)")

    def _extract_umn(self, files: dict, log) -> None:
        from . import umn as U
        d = self.disc
        n0 = len(self._units)
        pages = sorted(f.path for f in d.list(".uml") if f.path.lower().startswith("umn\\"))
        for path in pages:
            data = d.read(path)
            files[path] = {"size": len(data), "max_size": 1 << 20, "group": d.find(path).group}
            num = path.rsplit("\\", 1)[-1].split(".")[0]
            is_mail = int(num) < 9000
            page = U.parse_uml(data)
            fixed = False
            for k, pc in enumerate(U.split_uml_text(page.text, is_mail)):
                if pc.kind != "fixed" and re.search(rb"[A-Za-z]{2}", pc.raw):
                    box = {"subject": "uml_subject", "sender": "uml_sender",
                           "title": "uml_title"}.get(pc.kind, "uml_body")
                    extra = {"fixed_start": fixed,
                             "source_px": max(w for w, _ in _uml_measure(pc.raw, self.font(1), fixed))}
                    if pc.kind == "subject":
                        extra["max_bytes"] = 54
                    elif pc.kind == "sender":
                        extra["max_bytes"] = 55
                    ent = self._add("umn", pc.raw, {"src": "umn", "path": path, "piece": k},
                              kind="mail" if is_mail else "database", box=box, file=path,
                              group=pc.kind, bucket=("umn_mail_" if is_mail else "umn_db_") + num,
                              extra=extra, key_extra=(fixed,) if box == "uml_body" else ())
                    ent["source_px"] = max(ent.get("source_px", 0), extra["source_px"])
                fixed = _uml_fixed_after(pc.raw, fixed)
        for name in ("umn\\header.lst", "umn\\dbheader.lst"):
            files[name] = {"size": d.find(name).stored, "max_size": 1 << 20, "group": d.find(name).group}
        for f in sorted(d.list(".txt"), key=lambda f: f.path):
            if not re.match(r"umn\\event\d\d\.txt$", f.path.lower()):
                continue
            data = d.read(f.path)
            files[f.path] = {"size": len(data), "max_size": 1 << 20, "group": f.group}
            num = f.path[-6:-4]
            for m in U.parse_event(data):
                if m.memo or not re.search(rb"[A-Za-z]{2}", m.raw):
                    continue
                self._add("umn", m.raw, {"src": "umn", "path": f.path, "msg": m.index},
                          kind="dialogue", box="event", file=f.path,
                          speaker={"SHION": "Shion", "UKUN": "U-kun"}.get(m.speaker, m.speaker),
                          bucket="umn_event" + num)
        path = "endou\\umn\\umntxt.bin"
        if path in d.files:
            data = d.read(path)
            files[path] = {"size": len(data), "max_size": len(data), "group": d.find(path).group}
            for i, (name, desc) in enumerate(U.parse_plugins(data)):
                for field, raw, box, mx in (("name", name, "plugin_name", 31),
                                            ("desc", desc, "plugin_desc", 95)):
                    if raw.strip():
                        self._add("umn", raw, {"src": "umn", "path": path, "plugin": i, "field": field},
                                  kind="name" if field == "name" else "ui", box=box, file=path,
                                  bucket="umn_plugins", extra={"max_bytes": mx})
        log(f"  umn: {len(self._units) - n0} units from {len(pages)} pages, event texts, Plug-ins")

    def _extract_think(self, files: dict, log) -> None:
        d = self.disc
        sources = {}
        for af in sorted(d.list(".bin"), key=lambda f: f.path.lower()):
            if not think.PATH.fullmatch(af.path):
                continue
            if af.packed:
                log(f"  think: skipped ARX-packed {af.path}")
                continue
            sources[af.path] = d.read(af.path)
        copies = think.scene_copies(d, sources, log)
        n0 = len(self._units)
        text_files, scene_files = set(), set()
        for path, data in sources.items():
            path_copies = copies.get(think.pad_entry(data), [])
            bucket = path.rsplit("\\", 1)[-1].split(".")[0]
            self._prev = None
            for msg in think.messages(data):
                if not re.search(rb"[A-Za-z]{2}", msg.raw):
                    continue
                text_files.add(path)
                self._add("think", msg.raw, {"path": path, "pc": msg.pc, "timer": msg.timer,
                                             "group": msg.group},
                          kind="dialogue", box="think_timed" if msg.timer else "think_page",
                          file=path, group=msg.group, bucket=bucket,
                          extra={"euc": T.euc_preferences(msg.raw)})
            if path not in text_files:
                continue
            files[path] = {"size": len(data), "max_size": think.SLOT, "group": d.find(path).group,
                           "scene_copies": path_copies}
            for scene, entry in path_copies:
                af = d.find(scene)
                scene_files.add(scene)
                # The archive itself has no fixed slot. Show the growth
                # possible through its embedded, 0x4000-byte think slots.
                info = files.setdefault(scene, {"size": af.stored, "max_size": af.stored,
                                                "group": af.group})
                entries = info.setdefault("think_entries", [])
                if entry not in entries:
                    entries.append(entry)
                    info["max_size"] += think.SLOT - len(think.pad_entry(data))
        log(f"  think: {len(self._units) - n0} units from {len(text_files)} scripts "
            f"and copies in {len(scene_files)} scene archives")

    def _extract_tables(self, files: dict, log) -> None:
        d = self.disc
        for af in d.list(""):
            key = af.path.lower()
            if key not in tables.PATHS:
                continue
            if af.packed:
                log(f"  dat: skipped ARX-packed {af.path}")
                continue
            data = d.read(af.path)
            limit = {tables.CARD: tables.CARD_SLOT, tables.MAPEX: tables.MAP_SLOT}.get(key, len(data))
            files[af.path] = {"size": len(data), "max_size": limit, "group": af.group}
            n0 = len(self._units)
            self._prev = None
            for field in tables.fields(af.path, data):
                if not field.raw.strip():
                    continue
                font_bytes = field.font_bytes
                extra = {"euc": T.euc_preferences(font_bytes)}
                if field.max_bytes is not None:
                    extra["max_bytes"] = field.max_bytes
                ent = self._add("dat", field.raw, {"path": af.path, "key": field.key,
                                                   "group": field.group},
                                kind=field.kind, box=field.box, file=af.path, group=field.group,
                                bucket=tables.PATHS[key], key_extra=(field.box,),
                                extra=extra)
                ent["source"] = T.decode(font_bytes)
            log(f"  dat: {len(self._units) - n0} units from {af.path}")

    @property
    def movie_source(self) -> Path:
        return self.root / "work" / self.game / "movies" / "subs.json"

    def _extract_movies(self, log) -> list[dict]:
        try:
            doc = moviesubs.read_source(self.movie_source)
        except FileNotFoundError:
            log(f"  movie: {self.movie_source} missing, skipping")
            return []
        fps = Fraction(doc["fps"])
        units = []
        buckets = 0
        for movie, entries in doc["movies"].items():
            bucket = "mv" + movie
            seen = {}
            prev = None
            # Keep source JSON indexes for the pack, independent of caption order.
            for index, entry in sorted(enumerate(entries),
                                       key=lambda pair: (pair[1]["start"], pair[1]["end"])):
                if entry.get("false_positive"):
                    continue
                source = entry["source"]
                occ = {"movie": movie, "index": index,
                       **{k: entry[k] for k in ("start", "end", "box")}}
                duration = float((occ["end"] - occ["start"]) / fps)
                if source not in seen:
                    digest = hashlib.sha1(movie.encode() + b"\0" + source.encode()).hexdigest()[:10]
                    unit = seen[source] = {
                        "id": f"{self.game}-m{digest}", "src": "movie", "source": source,
                        "kind": "movie", "box": "movie", "file": bucket, "bucket": bucket,
                        "order": self._order + len(units), "speaker": None, "group": None,
                        "prev": prev["id"] if prev else None, "next": None, "occurrences": [],
                        "source_lines": source.count("\n") + 1, "duration_seconds": duration,
                    }
                    # The unit chain follows first appearances. Repeats retain all
                    # their timing/geometry without sending context back in a loop.
                    if prev:
                        prev["next"] = unit["id"]
                    prev = unit
                    units.append(unit)
                unit = seen[source]
                unit["occurrences"].append(occ)
                unit["duration_seconds"] = min(unit["duration_seconds"], duration)
            buckets += bool(seen)
        log(f"  movie: {len(units)} units from {buckets} movies")
        return units

    def write_movie_pack(self, catalog: dict, encoded: dict[str, bytes],
                         translations: dict[str, dict], output: Path) -> int:
        data, texts = {}, {}
        for unit in catalog["units"]:
            uid = unit["id"]
            if unit.get("src") != "movie" or uid not in encoded:
                continue
            for occ in unit["occurrences"]:
                key = moviesubs.line_key(occ["movie"], occ["index"])
                data[key] = encoded[uid]
                texts[key] = translations[uid]["text"]
        if data:
            moviesubs.write_pack(self.movie_source, data, output, texts=texts)
        return len(data)

    # -- measuring ---------------------------------------------------------------
    def encode(self, text: str, lang_cfg: dict | None = None, *, unit: dict | None = None) -> bytes:
        self.font_files()
        subs = {k: v for k, v in ((lang_cfg or {}).get("substitutions") or {}).items()
                if k not in T.CHAR_ESCAPES}
        return T.encode(text, subs, euc=(unit or {}).get("euc", ""))

    def tags(self, text: str):
        return T.tags(text)

    def ctrl_codes(self, text: str) -> list[str]:
        return T.ctrl_codes(text)

    def fit(self, text: str, box: str, lang_cfg: dict | None = None, encoded: bytes | None = None,
            font: int = 1, unit: dict | None = None) -> dict:
        """Lays text out in a box. Returns lines [(px, text)], limits and
        problems ("errors" block the build, "warnings" are for review)."""
        b = BOXES[box]
        unit = unit or {}
        limit = b["limit"]
        if box in ("ui", "name") and unit.get("source_px"):
            # guide only: the original's width plus a quarter
            limit = max(int(unit["source_px"] * 1.25) + 10, 60)
        errors, warnings = [], []
        res = {"lines": [], "errors": errors, "warnings": warnings, "limit": limit,
               "max_lines": b["lines"], "bytes": 0}
        if box == "tag":
            from .cstr import TAG_CHARS
            body = re.sub(r"^\{01\}", "", text)
            body_plain = re.sub(r"\{03[0-9A-Fa-f]{2}\}", "", body)
            bad = sorted({c for c in body_plain if c not in TAG_CHARS})
            if bad:
                errors.append("the tag font cannot draw: " + " ".join(bad) +
                              " (only A-Z a-z 0-9 space : / . -; write ae oe ue ss)")
                return res
            raw = (b"\x01" if body != text else b"") + self.encode(body, lang_cfg)
            src_len = len(re.sub(r"^\{01\}|\{03[0-9A-Fa-f]{2}\}", "", unit.get("source", ""))) or len(body_plain)
            res["lines"] = [(len(body_plain), body_plain)]
            res["bytes"] = len(raw)
            if text.startswith("{01}") != unit.get("source", "").startswith("{01}"):
                errors.append("keep the leading {01} (right alignment) exactly as in the source")
            if len(body_plain) > src_len + 2:
                warnings.append(f"{len(body_plain)} characters, original {src_len}: the label "
                                "sits in a fixed layout, keep it about as long")
            self._check_bytes(raw, unit, errors)
            return res
        if box == "battle_name":
            from .cstr import BATTLE_NAME_CHARS
            # characters of the original are drawable too (menuJpText4 pairs such as β)
            bad = sorted({c for c in text if c not in BATTLE_NAME_CHARS
                          and c not in unit.get("source", "")})
            if bad:
                errors.append("the battle font cannot draw: " + " ".join(bad) +
                              " (write ae oe ue ss; allowed: letters, digits, space . ' / -)")
                return res
            raw = self.encode(text, lang_cfg)
            res["lines"] = [(10 * len(text), text)]
            res["bytes"] = len(raw)
            if len(text) > 16:
                warnings.append(f"{len(text)} characters, the battle window centres at most 16")
            self._check_bytes(raw, unit, errors)
            return res
        try:
            raw = encoded if encoded is not None else self.encode(text, lang_cfg, unit=unit)
        except T.EncodeError as e:
            errors.append(str(e))
            return res
        res["bytes"] = len(raw)
        if box == "movie":
            if not moviesubs.valid_text(raw):
                errors.append("movie subtitles require nonempty text without control codes other than LF")
                return res
            self._check_bytes(raw, {"max_bytes": moviesubs.MAX_TEXT_BYTES}, errors)
            # The retail overlay uses the active font, normally font1
            # (xglFontInitial / InitCfSystem), with movieCaptionControl.
            f = self.font(1)
            for i, row in enumerate(raw.split(b"\n"), 1):
                width = moviesubs.row_width(row, f)
                res["lines"].append((width, T.decode(row)))
                if width > limit:
                    errors.append(f"line {i} is {width} px, limit {limit} px (no automatic wrapping)")
            if len(res["lines"]) > b["lines"]:
                errors.append(f"{len(res['lines'])} lines, at most {b['lines']}")
            return res
        f = self.font(font)
        res_lines = res["lines"]
        if b.get("manual") or b.get("emessage"):
            self._fit_archive_text(raw, box, unit, res, f)
            return res
        if box == "label":
            m = re.search(rb"label\(([^)]*)\)", raw)
            name = m.group(1) if m else raw
            w = T.measure(name, f)[0]
            res_lines.append((w, T.decode(name)))
            if w > limit:
                warnings.append(f"name is {w} px, limit {limit} px")
        elif box in ("menu", "ui", "name", "uml_subject", "uml_sender", "uml_title",
                     "plugin_name", "plugin_desc"):
            plain = T.TAG_RE.sub("", raw.decode("latin-1")).encode("latin-1")
            for w, line in zip(T.measure(plain, f), plain.split(b"\n")):
                res_lines.append((w, T.decode(line)))
                if w > limit:
                    msg = f"line is {w} px, limit {limit} px"
                    if box in ("ui", "name"):
                        msg += f" (original {unit.get('source_px')} px: check that it fits its window)"
                    warnings.append(msg)
            if b["lines"] and len(res_lines) > b["lines"]:
                errors.append(f"{len(res_lines)} lines, at most {b['lines']}")
        elif box == "uml_body":
            limit = res["limit"] = max(limit, unit.get("source_px", 0))
            for w, line in _uml_measure(raw, f, unit.get("fixed_start", False)):
                res_lines.append((w, T.decode(line)))
                if w > limit:
                    errors.append(f"line {len(res_lines)} is {w} px, the page is {limit} px "
                                  "(no automatic wrapping: add a line break)")
        else:
            pages = [raw] if box != "event" else raw.split(b"\x1f")
            for pi, page in enumerate(pages):
                if box == "event" and pi == len(pages) - 1 and not page.strip(b"\n"):
                    break
                plines = T.layout(page, f, limit)
                for w, lb, forced, nb in plines:
                    res_lines.append((w, T.decode(lb)))
                    if forced:
                        errors.append(f"a word alone is wider than the box ({w} px > {limit} px)")
                    if nb >= b.get("line_bytes", 1 << 30):
                        errors.append(f"line uses {nb} of {b['line_bytes']} buffer bytes")
                if box == "event" and len(plines) > b["lines"]:
                    errors.append(f"page {pi + 1} has {len(plines)} lines, at most {b['lines']} "
                                  "(start a new page with {1F})")
            if box == "scene":
                for i, w in enumerate(T.measure(raw, f)):
                    if w >= limit:
                        errors.append(f"manual line {i + 1} is {w} px, limit {limit} px: "
                                      "add a line break (\\n)")
        for name, arg in T.tags(raw.decode("latin-1")):
            if name == "label" and len(arg) >= 0x80:
                errors.append("speaker label longer than 127 bytes")
        self._check_bytes(raw, unit, errors)
        return res

    @staticmethod
    def _check_bytes(raw: bytes, unit: dict, errors: list) -> None:
        mx = unit.get("max_bytes")
        if mx is not None and len(raw) > mx:
            errors.append(f"{len(raw)} bytes, the game has room for {mx} "
                          f"({len(raw) - mx} too many)")

    def _fit_archive_text(self, raw, box, unit, res, font):
        b = BOXES[box]
        errors, warnings = res["errors"], res["warnings"]
        if b"\0" in raw:
            errors.append("text has an embedded NUL terminator")
        try:
            stored = tables.card_storage(raw) if box in tables.CARD_CONVERTED else raw
        except ValueError as e:
            errors.append(str(e))
            return
        res["bytes"] = len(stored)
        self._check_bytes(stored, unit, errors)
        for i, (page, lines) in enumerate(T.display_pages(
                raw, font, b.get("wrap"), emessage=b.get("emessage", False)), 1):
            res["lines"].extend((width, T.decode(line)) for width, line in lines)
            if b["lines"] and len(lines) > b["lines"]:
                warnings.append(f"page {i}: {len(lines)} lines, {b['lines']} fit in the window")
            for width, _ in lines:
                if width > b["limit"]:
                    warnings.append(f"line is {width} px, window guide is {b['limit']} px")
            if b.get("emessage") and len(page) + 32 + 64 + 8 * page.count(b"\x1e") >= 4096:
                errors.append(f"page {i} can overflow eMessage's 4096-byte rendering buffer")
        if box == "think_timed" and len(res["lines"]) > unit.get("source_lines", len(res["lines"])):
            warnings.append("more lines than the original timed message")

    # -- building ------------------------------------------------------------------
    def build(self, catalog: dict, translated: dict[str, bytes], strip_debug: bool = False,
              log=print) -> dict[str, bytes]:
        """translated: unit id -> encoded bytes. Returns the changed files:
        archive path -> bytes, or "iso:NAME" -> bytes for SLUS/overlays.
        Raises BudgetError when something does not fit."""
        by_src = defaultdict(list)
        for u in catalog["units"]:
            b = translated.get(u["id"])
            if b is not None:
                by_src[u.get("src", "evt")].append((u, b))
        out, problems = {}, []
        self._build_evt(catalog, by_src["evt"], strip_debug, out, problems)
        self._build_cstr(by_src["cstr"], out, problems)
        self._build_umn(by_src["umn"], out, problems)
        self._build_archive_text(catalog, by_src["think"], by_src["dat"], out, problems)
        if problems:
            raise BudgetError(problems)
        if out:
            out.update(self.font_files())
        return out

    def _build_archive_text(self, catalog, think_items, dat_items, out, problems):
        by_file = defaultdict(dict)
        scenes = defaultdict(dict)
        for items, field in ((think_items, "pc"), (dat_items, "key")):
            for u, raw in items:
                for occ in u["occurrences"]:
                    by_file[occ["path"]][occ[field]] = raw
        for path, replacements in sorted(by_file.items()):
            af = self.disc.find(path)
            if af.packed:
                problems.append(f"{path}: cannot replace an ARX-packed file")
                continue
            source = self.disc.read(path)
            try:
                if think.PATH.fullmatch(path):
                    target = think.rebuild(source, replacements)
                    if target != source:
                        for scene, entry in catalog["files"][path]["scene_copies"]:
                            pair = (think.pad_entry(source), think.pad_entry(target))
                            previous = scenes[scene].setdefault(entry, pair)
                            if previous != pair:
                                raise ValueError(f"{scene}: shared think entry {entry} "
                                                 "has conflicting replacements")
                else:
                    target = tables.rebuild(path, source, replacements)
            except ValueError as e:
                problems.append(f"{path}: {e}")
                continue
            if target != source:
                out[path] = target
        for path, replacements in sorted(scenes.items()):
            af = self.disc.find(path)
            if af.packed:
                problems.append(f"{path}: cannot replace an ARX-packed scene archive")
                continue
            source = self.disc.read(path)
            try:
                _, entries = think.scene_entries(source)
                for entry, (expected, _) in replacements.items():
                    if not 0 <= entry < len(entries):
                        raise ValueError(f"think entry {entry} no longer exists, re-extract the catalog")
                    start, end = entries[entry]
                    if source[start:end] != expected:
                        raise ValueError(f"think entry {entry} differs from its standalone file, "
                                         "re-extract the catalog")
                target = think.rebuild_scene(source, {i: target for i, (_, target) in replacements.items()})
            except ValueError as e:
                problems.append(f"{path}: {e}")
                continue
            if target != source:
                out[path] = target

    def _build_evt(self, catalog, items, strip_debug, out, problems):
        by_occ = defaultdict(dict)   # path -> (class, utf8 index) -> bytes
        for u, b in items:
            for path, cls, idx in u["occurrences"]:
                by_occ[path][(cls, idx)] = b
        paths = set(by_occ)
        if strip_debug:
            paths |= {p for p, f in catalog["files"].items() if p.lower().endswith(".evt")}
        for path in sorted(paths):
            raw = self.disc.read(path)
            new_groups = []
            changed = False
            for gname, entries in pdb.parse(raw):
                ne = []
                for ename, blob in entries:
                    key = f"{gname}/{ename}"
                    repl = {idx: b + b"\0" for (cls, idx), b in by_occ[path].items() if cls == key}
                    if strip_debug and len(blob) > 24:
                        cf0 = J.parse(blob)
                        sinks = defaultdict(set)
                        for u in J.string_uses(cf0):
                            sinks[u.utf8_index].add(u.sink)
                        for idx, ss in sinks.items():
                            if ss == {"call:System.println"} and idx not in repl and len(cf0.utf8(idx)) > 2:
                                repl[idx] = b" \0"
                    if repl:
                        cf = J.parse(blob)
                        repl = {i: b for i, b in repl.items() if cf.utf8(i) != b}
                    if repl:
                        blob = J.rebuild(cf, repl)
                        changed = True
                    ne.append((ename, blob))
                new_groups.append((gname, ne))
            if not changed:
                continue
            data = pdb.build(new_groups)
            limit = catalog["files"].get(path, {}).get("max_size", SCRIPT_SLOT)
            if len(data) > limit:
                problems.append(f"{path}: {len(data)} bytes, slot holds {limit} "
                                f"({len(data) - limit} too many)")
            out[path] = data

    def _build_cstr(self, items, out, problems):
        bins: dict[str, bytearray] = {}
        for u, b in items:
            for o in u["occurrences"]:
                if len(b) + 1 > o["slot"]:
                    problems.append(f"{u['id']} ({o['file']} {o['symbol']}): {len(b)} bytes, "
                                    f"room for {o['slot'] - 1}")
                    continue
                data = bins.get(o["bin"])
                if data is None:
                    data = bins[o["bin"]] = bytearray(self.disc.read_iso_file(o["bin"]))
                data[o["offset"]:o["offset"] + o["slot"]] = b + b"\0" * (o["slot"] - len(b))
        for name, data in bins.items():
            if bytes(data) != self.disc.read_iso_file(name):
                out["iso:" + name] = bytes(data)

    def _build_umn(self, items, out, problems):
        if not items:
            return
        from . import umn as U
        d = self.disc
        pieces = defaultdict(dict)    # page path -> piece index -> bytes
        msgs = defaultdict(dict)      # event path -> msg index -> bytes
        plugins = defaultdict(dict)   # plugin index -> field -> bytes
        for u, b in items:
            for o in u["occurrences"]:
                if "piece" in o:
                    pieces[o["path"]][o["piece"]] = b
                elif "msg" in o:
                    msgs[o["path"]][o["msg"]] = b
                elif "plugin" in o:
                    plugins[o["plugin"]][o["field"]] = b
        new_texts = {False: {}, True: {}}     # is_mail -> {id: new page bytes}
        for path, repl in sorted(pieces.items()):
            num = int(path.rsplit("\\", 1)[-1].split(".")[0])
            is_mail = num < 9000
            page = U.parse_uml(d.read(path))
            parts = U.split_uml_text(page.text, is_mail)
            text = b"".join(repl.get(i, p.raw) for i, p in enumerate(parts))
            if len(text) > U.UML_MAX_TEXT:
                problems.append(f"{path}: text {len(text)} bytes, the page holds {U.UML_MAX_TEXT}")
                continue
            if text != page.text:
                out[path] = U.build_uml(page, text)
                new_texts[is_mail][num] = out[path]
        for is_mail, name in ((True, "umn\\header.lst"), (False, "umn\\dbheader.lst")):
            if new_texts[is_mail]:
                try:
                    recs = U.sync_header_list(U.parse_header_list(d.read(name)), new_texts[is_mail])
                    out[name] = U.build_header_list(recs)
                except ValueError as e:
                    problems.append(f"{name}: {e}")
        if "umn\\dbheader.lst" in out:
            # the database list follows db_fileno.txt: sort it by the new titles
            try:
                recs = U.parse_header_list(out["umn\\dbheader.lst"])
                titles = {r["id"]: re.sub(r"\{[0-9A-F]+\}", "", T.decode(r["line1"])) for r in recs}
                name = "umn\\db_fileno.txt"
                data = d.read(name)
                new = U.build_db_fileno(data, titles)
                if U.read_db_fileno(new) != U.read_db_fileno(data):
                    out[name] = new
            except ValueError as e:
                problems.append(f"umn\\db_fileno.txt: {e}")
        for path, repl in sorted(msgs.items()):
            data = d.read(path)
            new = U.build_event(data, repl)
            if new != data:
                out[path] = new
        if plugins:
            path = "endou\\umn\\umntxt.bin"
            data = d.read(path)
            try:
                new = U.build_plugins(data, {i: (f.get("name"), f.get("desc")) for i, f in plugins.items()})
            except ValueError as e:
                problems.append(f"{path}: {e}")
            else:
                if new != data:
                    out[path] = new

    def build_sources(self, catalog: dict, translated: dict[str, bytes], src_dir: str) -> list[str]:
        """Rewrites the translated program texts in a C source tree (the port's
        game repository or a decomp checkout), keeping every array's size, so
        the PC build shows the same text as the patched disc. Returns the
        files changed."""
        from . import cstr as C
        import os
        strings = C.scan_sources(src_dir)
        by_sym = {(cs.file, cs.symbol): cs for cs in strings if cs.symbol}
        by_inline = {(cs.file, cs.function, cs.raw): cs for cs in strings if not cs.symbol}
        edits = defaultdict(dict)     # file -> cs key -> {seg_offset: (slot, bytes)}
        missing = []
        for u in catalog["units"]:
            b = translated.get(u["id"])
            if b is None or u.get("src") != "cstr":
                continue
            for o in u["occurrences"]:
                key = (o["file"], o["symbol"]) if o["symbol"] else None
                cs = by_sym.get(key) if key else None
                if cs is None and not o["symbol"]:
                    old = self.encode(u["source"])
                    cs = by_inline.get((o["file"], o["function"], old))
                if cs is None:
                    missing.append(f"{o['file']} {o['symbol'] or o['function']}")
                    continue
                edits[o["file"]].setdefault(id(cs), [cs, {}])[1][o["seg_offset"]] = (o["slot"], b)
        if missing:
            raise BudgetError(["not found in the source tree (changed since extraction?): " + m
                               for m in missing])
        changed = []
        for file, items in sorted(edits.items()):
            path = os.path.join(src_dir, file)
            text = open(path, encoding="latin-1").read()
            # rewrite from the end so earlier spans stay valid
            for cs, segs in sorted(items.values(), key=lambda x: -x[0].span[0]):
                size = cs.decl_size or (len(cs.raw) + 1)
                buf = bytearray(cs.raw.ljust(size, b"\0"))
                for off, (slot, b) in segs.items():
                    buf[off:off + slot] = b + b"\0" * (slot - len(b))
                new_raw = bytes(buf)
                if cs.decl_size:
                    new_raw = new_raw.rstrip(b"\0")
                    # keep a trailing control operand 00 implicit: the array is zero filled
                else:
                    new_raw = new_raw[:-1]
                text = C.patch_source(text, cs, new_raw)
            with open(path, "w", encoding="latin-1", newline="") as fo:
                fo.write(text)
            changed.append(file)
        return changed

    def file_sizes(self, catalog: dict, translated: dict[str, bytes], strip_debug=False) -> dict:
        try:
            files = self.build(catalog, translated, strip_debug=strip_debug, log=lambda *a: None)
        except BudgetError as e:
            return {"over": e.problems}
        return {p: len(b) for p, b in files.items()}

    def write_iso(self, files: dict[str, bytes], out_iso: str, log=print):
        discmod.patch_iso(self.iso, out_iso, files, log=log)


def _uml_fixed_after(raw: bytes, fixed: bool) -> bool:
    """Fixed-box mode of UML text after raw (15 02 04 xx switches it, see umn.py)."""
    for u in T.units(raw):
        if u[0] == "ctrl":
            fixed = _fixed_switch(u[1], fixed)
    return fixed


def _fixed_switch(code: bytes, fixed: bool) -> bool:
    if len(code) == 4 and code[0] == 0x15 and code[1] == 2 and code[2] == 4:
        return code[3] != 0
    return fixed


def _uml_measure(raw: bytes, font: T.Font, fixed: bool):
    """Manual lines of UML text: (px, raw); fixed-box mode draws 10 px per glyph."""
    lines, w, cur = [], 0, bytearray()
    for u in T.units(raw):
        if u[0] == "nl":
            lines.append((w, bytes(cur)))
            w, cur = 0, bytearray()
            continue
        if u[0] == "ctrl":
            fixed = _fixed_switch(u[1], fixed)
            cur += u[1]
            continue
        if u[0] == "tag":
            cur += u[1]
            continue
        if fixed and u[0] in ("char", "space") and T.check_proportional(u[1], u[2]) >= 0:
            w += 10
        else:
            w += T.unit_width(font, u)
        cur += u[4]
    lines.append((w, bytes(cur)))
    return lines


class BudgetError(Exception):
    def __init__(self, problems):
        super().__init__("\n".join(problems))
        self.problems = problems


def _fullwidth_to_ascii(s: str) -> str:
    """Line buffers hold full-width EUC codes; show them as plain text again."""
    out = []
    for c in s:
        o = ord(c)
        if 0xFF01 <= o <= 0xFF5E:
            out.append(chr(o - 0xFEE0))
        elif c == "　":
            out.append(" ")
        else:
            out.append(c)
    return "".join(out)


def tag_decode(raw: bytes) -> str:
    """Source text of a tag-font label: a leading 0x01 is the right-align flag
    of PrintTagFont (end_print.c), not the font's X-position code."""
    if raw[:1] == b"\x01":
        return "{01}" + T.decode(raw[1:])
    return T.decode(raw)
