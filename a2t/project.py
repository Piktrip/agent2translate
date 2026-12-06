"""Generic project model of agent2translate: config, source catalogs,
translation store, glossary. Nothing in here knows about a specific game;
games come in as plugins (a2t/games/<name>/plugin.py)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import importlib
import json
import os
import re
from pathlib import Path

STATUSES = ("draft", "reviewed", "final")


def _load(p: Path, default=None):
    if not p.exists():
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _save(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=False)
        f.write("\n")
    os.replace(tmp, p)


def src_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def find_project(start: str | None = None) -> Path:
    env = os.environ.get("A2T_PROJECT")
    if env:
        return Path(env).resolve()
    p = Path(start or os.getcwd()).resolve()
    for q in [p, *p.parents]:
        if (q / "a2t.json").exists():
            return q
    default = Path(__file__).resolve().parent.parent / "projects"
    found = sorted(default.glob("*/a2t.json"))
    if len(found) == 1:
        return found[0].parent
    raise SystemExit("no a2t.json found (run inside a project folder or set A2T_PROJECT)")


class Project:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.cfg = _load(self.root / "a2t.json")
        self.local = _load(self.root / "a2t.local.json", {}) or {}
        self.work = self.root / "work"
        self._plugins = {}
        self._catalogs = {}
        self._glossary = None

    # -- games ----------------------------------------------------------------
    @property
    def games(self) -> list[str]:
        return [g for g, c in self.cfg["games"].items() if c.get("enabled", True)]

    def plugin(self, game: str):
        if game not in self._plugins:
            gcfg = self.cfg["games"][game]
            mod = importlib.import_module(f"a2t.games.{gcfg['plugin']}.plugin")
            cls = getattr(mod, gcfg.get("class", "Plugin"), None) or mod.XenosagaPlugin
            local = (self.local.get("games") or {}).get(game, {})
            self._plugins[game] = cls(game, gcfg, local)
            self._plugins[game].root = self.root
        return self._plugins[game]

    def catalog_path(self, game: str) -> Path:
        return self.work / game / "catalog.json"

    def catalog(self, game: str) -> dict:
        if game not in self._catalogs:
            c = _load(self.catalog_path(game))
            if c is None:
                raise SystemExit(f"{game}: no catalog yet, run: a2t extract {game}")
            c["by_id"] = {u["id"]: u for u in c["units"]}
            self._catalogs[game] = c
        return self._catalogs[game]

    def save_catalog(self, game: str, cat: dict) -> None:
        _save(self.catalog_path(game), cat)
        self._catalogs.pop(game, None)

    def game_of(self, uid: str) -> str:
        g = uid.split("-", 1)[0]
        if g not in self.cfg["games"]:
            raise SystemExit(f"unknown unit id {uid}")
        return g

    def unit(self, uid: str) -> dict:
        u = self.catalog(self.game_of(uid))["by_id"].get(uid)
        if u is None:
            raise SystemExit(f"unknown unit id {uid}")
        return u

    # -- languages --------------------------------------------------------------
    def lang_cfg(self, lang: str) -> dict:
        langs = self.cfg.get("languages", {})
        if lang not in langs:
            raise SystemExit(f"language {lang} is not set up in a2t.json")
        return langs[lang]

    # -- translation store --------------------------------------------------------
    # translations/<lang>/<game>/<bucket>.json : {unit id: {text, status, src, ...}}
    def bucket_of(self, unit: dict) -> str:
        if unit.get("bucket"):
            return unit["bucket"]
        f = unit["file"].replace("\\", "/")
        return re.sub(r"\.\w+$", "", f.split("/")[-1])

    def tpath(self, lang: str, game: str, bucket: str) -> Path:
        return self.root / "translations" / lang / game / f"{bucket}.json"

    def translations(self, lang: str, game: str) -> dict[str, dict]:
        res = {}
        d = self.root / "translations" / lang / game
        if d.exists():
            for p in sorted(d.glob("*.json")):
                res.update(_load(p, {}))
        return res

    def set_translations(self, lang: str, items: list[tuple[dict, dict]]) -> None:
        """items: (unit, record) pairs; record has text/status/note/by."""
        buckets: dict[Path, list] = {}
        for unit, rec in items:
            g = self.game_of(unit["id"])
            buckets.setdefault(self.tpath(lang, g, self.bucket_of(unit)), []).append((unit, rec))
        for p, lst in buckets.items():
            data = _load(p, {})
            for unit, rec in lst:
                old = data.get(unit["id"], {})
                new = {"text": rec["text"], "status": rec.get("status") or old.get("status") or "draft",
                       "src": src_hash(unit["source"])}
                for k in ("note", "by"):
                    if rec.get(k):
                        new[k] = rec[k]
                new["date"] = _dt.date.today().isoformat()
                data[unit["id"]] = new
            _save(p, dict(sorted(data.items(), key=lambda kv: kv[0])))

    def remove_translation(self, lang: str, unit: dict) -> bool:
        p = self.tpath(lang, self.game_of(unit["id"]), self.bucket_of(unit))
        data = _load(p, {})
        if unit["id"] in data:
            del data[unit["id"]]
            _save(p, data)
            return True
        return False

    # -- glossary ----------------------------------------------------------------
    @property
    def glossary(self) -> "Glossary":
        if self._glossary is None:
            self._glossary = Glossary(self.root / "glossary.json")
        return self._glossary


class Glossary:
    """Shared terminology for all games of a project.

    {"terms": [{"term": "KOS-MOS", "kind": "name", "games": ["ep1", ...],
                "targets": {"de": {"text": "KOS-MOS", "forms": [...], "status": "fixed",
                                   "note": "..."}},
                "note": "...", "case": true}],
     "forbidden": {"de": [{"text": "...", "use": "...", "note": "..."}]}}
    """

    def __init__(self, path: Path):
        self.path = path
        self.data = _load(path, {"terms": [], "forbidden": {}})
        self.data.setdefault("terms", [])
        self.data.setdefault("forbidden", {})

    def save(self):
        self.data["terms"].sort(key=lambda t: t["term"].lower())
        _save(self.path, self.data)

    @property
    def terms(self):
        return self.data["terms"]

    def get(self, term: str):
        for t in self.terms:
            if t["term"] == term:
                return t
        return None

    def _rx(self, t):
        flags = 0 if t.get("case", True) else re.I
        return re.compile(r"(?<![\w-])" + re.escape(t["term"]) + r"(?![\w-])", flags)

    def hits(self, source: str, game: str | None = None):
        """Terms occurring in source. A term whose every occurrence lies inside
        a longer matching term ("Chief" in "Chief Engineer") is left out."""
        found = []
        for t in self.terms:
            if game and t.get("games") and game not in t["games"]:
                continue
            spans = [m.span() for m in self._rx(t).finditer(source)]
            if spans:
                found.append((t, spans))
        res = []
        for t, spans in found:
            def covered(sp):
                return any(o is not t and a <= sp[0] and sp[1] <= b and b - a > sp[1] - sp[0]
                           for o, osp in found for a, b in osp)
            if not all(covered(sp) for sp in spans):
                res.append(t)
        return res

    def target(self, t, lang):
        return (t.get("targets") or {}).get(lang)

    def check(self, source: str, translation: str, lang: str, game: str | None = None):
        """Returns warnings for terms that should appear and forbidden words."""
        warns = []
        for t in self.hits(source, game):
            tg = self.target(t, lang)
            if not tg or not tg.get("text") or tg.get("status") not in ("fixed", "approved"):
                continue
            forms = [tg["text"], *tg.get("forms", [])]
            # German compounds count: "Äther" in "Ätherfähigkeiten", "U.M.N." in "U.M.N.-Zentrum",
            # and as the last part, lower case: "Tor" in "Transfertor", "Äther" in "Blitzätherangriff"
            flags = 0 if t.get("case", True) else re.I
            pats = [r"(?<!\w)" + re.escape(f) for f in forms]
            pats += [r"(?<=\w)" + re.escape(f[0].lower() + f[1:]) for f in forms if f[:1].isupper() and " " not in f]
            flat = re.sub(r"\s+", " ", translation)   # terms broken across lines count
            if not any(re.search(p, flat, flags) for p in pats):
                warns.append(f"glossary: '{t['term']}' should be '{tg['text']}'"
                             + (f" (or {', '.join(tg.get('forms', []))})" if tg.get("forms") else ""))
        for fb in self.data["forbidden"].get(lang, []):
            if re.search(r"(?<![\w-])" + re.escape(fb["text"]) + r"(?![\w-])", translation):
                warns.append(f"glossary: avoid '{fb['text']}'" + (f", use '{fb['use']}'" if fb.get("use") else ""))
        return warns
