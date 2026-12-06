"""a2t: the agent2translate command line. Run `a2t help` for an overview."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .checks import check_unit, format_fit
from .project import Project, find_project, src_hash, STATUSES, _load, _save


def _prj(args) -> Project:
    return Project(find_project(getattr(args, "project", None)))


def _games(prj, args):
    g = getattr(args, "game", None)
    return [g] if g else [x for x in prj.games if prj.catalog_path(x).exists()]


def _lang(prj, args):
    lang = getattr(args, "lang", None) or prj.cfg.get("default_lang")
    if not lang:
        raise SystemExit("give --lang")
    prj.lang_cfg(lang)
    return lang


def _short(path: str) -> str:
    return re.sub(r"\.\w+$", "", path.replace("\\", "/").split("/")[-1])


# ---- extract -------------------------------------------------------------------

def cmd_extract(args):
    prj = _prj(args)
    for g in ([args.game] if args.game else prj.games):
        pl = prj.plugin(g)
        cat = pl.extract()
        cat["extracted"] = dt.datetime.now().isoformat(timespec="seconds")
        prj.save_catalog(g, cat)
        print(f"{g}: catalog written to {prj.catalog_path(g)}")
        # flag translations whose source changed
        for lang in prj.cfg.get("languages", {}):
            tr = prj.translations(lang, g)
            by = {u["id"]: u for u in cat["units"]}
            stale = [k for k, r in tr.items() if k in by and r.get("src") != src_hash(by[k]["source"])]
            orphan = [k for k in tr if k not in by]
            if stale or orphan:
                print(f"  {lang}: {len(stale)} translations with changed source, {len(orphan)} orphaned")


# ---- status --------------------------------------------------------------------

def cmd_status(args):
    prj = _prj(args)
    langs = [args.lang] if args.lang else list(prj.cfg.get("languages", {}))
    for g in _games(prj, args):
        cat = prj.catalog(g)
        units = cat["units"]
        kinds = Counter(u["kind"] for u in units)
        words = sum(len(re.sub(r"/\[[^\]]*\]", "", u["source"]).split()) for u in units)
        print(f"{g} ({prj.cfg['games'][g].get('title', g)}): {len(units)} units, ~{words} words  "
              + ", ".join(f"{k} {v}" for k, v in kinds.most_common()))
        for lang in langs:
            tr = prj.translations(lang, g)
            st = Counter(r.get("status", "draft") for k, r in tr.items() if k in cat["by_id"])
            done = sum(st.values())
            pct = 100.0 * done / max(1, len(units))
            print(f"  {lang}: {done}/{len(units)} translated ({pct:.1f}%)  "
                  + ", ".join(f"{s} {st[s]}" for s in STATUSES if st[s]))
            if args.files:
                per = defaultdict(lambda: [0, 0])
                for u in units:
                    b = prj.bucket_of(u)
                    per[b][1] += 1
                    if u["id"] in tr:
                        per[b][0] += 1
                for b, (d, n) in per.items():
                    if args.files == "open" and d == n:
                        continue
                    print(f"    {b:<12} {d:>4}/{n:<4}")


# ---- next / batches ----------------------------------------------------------------

def _ctx(prj, lang, u, tr, n_before=3):
    chain = []
    cat = prj.catalog(prj.game_of(u["id"]))
    p = u.get("prev")
    while p and len(chain) < n_before:
        pu = cat["by_id"].get(p)
        if not pu:
            break
        chain.append(pu)
        p = pu.get("prev")
    out = []
    for pu in reversed(chain):
        c = {"speaker": pu.get("speaker"), "source": pu["source"]}
        if pu["id"] in tr:
            c["target"] = tr[pu["id"]]["text"]
        out.append(c)
    return out


def cmd_next(args):
    prj = _prj(args)
    lang = _lang(prj, args)
    items = []
    games = _games(prj, args)
    for g in games:
        cat = prj.catalog(g)
        tr = prj.translations(lang, g)
        for u in cat["units"]:
            if args.file and prj.bucket_of(u).lower() != args.file.lower():
                continue
            if args.kind and u["kind"] != args.kind:
                continue
            rec = tr.get(u["id"])
            if args.review:
                if not rec or rec.get("status") != args.review:
                    continue
            elif args.stale:
                if not rec or rec.get("src") == src_hash(u["source"]):
                    continue
            elif rec:
                continue
            items.append((g, u, rec, tr))
            if len(items) >= args.count:
                break
        if len(items) >= args.count:
            break
    if not items:
        print("nothing to do for this selection")
        return
    gl = prj.glossary
    boxes_used = {}
    out_items = []
    for g, u, rec, tr in items:
        pl = prj.plugin(g)
        boxes_used[u["box"]] = pl.boxes[u["box"]]
        terms = {}
        for t in gl.hits(u["source"], g):
            tg = gl.target(t, lang)
            terms[t["term"]] = (tg or {}).get("text") or "(no decision yet)"
        it = {"id": u["id"], "kind": u["kind"], "box": u["box"], "file": _short(u["file"]),
              "speaker": u.get("speaker"), "context_before": _ctx(prj, lang, u, tr),
              "source": u["source"], "source_lines": u.get("source_lines")}
        if u.get("group"):
            it["group"] = u["group"]
        if u.get("max_bytes") is not None:
            it["max_bytes"] = u["max_bytes"]
        if u.get("source_px"):
            it["source_px"] = u["source_px"]
        if "duration_seconds" in u:
            it["duration_seconds"] = u["duration_seconds"]
        if terms:
            it["glossary"] = terms
        it["target"] = rec["text"] if rec else ""
        if rec and rec.get("note"):
            it["note"] = rec["note"]
        out_items.append(it)
    lc = prj.lang_cfg(lang)
    batch = {
        "a2t_batch": 1, "lang": lang, "created": dt.datetime.now().isoformat(timespec="seconds"),
        "instructions": (
            f"Translate each item's 'source' into {lc.get('name', lang)} and write it into 'target'. "
            "Keep every /[tag(...)] exactly (only the name inside /[label(...)] follows the glossary), "
            "and every {..} control code block and %d/%s placeholder. 'max_bytes' (if set) is the "
            "hard byte budget of that text in the game (umlauts and ß generally take 3 bytes). "
            "Keep \\n line breaks where they make sense for the box; see 'boxes'. Use real letters "
            "(ä ö ü ...), not #xx codes. 'context_before' shows the preceding lines. Then run: "
            "a2t check <this file>  and fix all errors, then: a2t apply <this file>"),
        "style_guide": lc.get("style"),
        "boxes": {k: {"limit_px": v["limit"], "lines_per_page": v["lines"], "about": v["desc"]}
                  for k, v in boxes_used.items()},
        "items": out_items,
    }
    bdir = prj.work / "batches" / lang
    bdir.mkdir(parents=True, exist_ok=True)
    name = args.name or dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    if args.file:
        name = f"{args.file}-{name}"
    p = bdir / f"{name}.json"
    _save(p, batch)
    print(f"{len(out_items)} items -> {p}")


def _batch_items(prj, path):
    b = _load(Path(path))
    if not b or "items" not in b:
        raise SystemExit(f"{path}: not a batch file")
    return b, b["items"]


def _report(prj, lang, unit, text, verbose=True, show_ok=False):
    r = check_unit(prj, lang, unit, text)
    bad = r["errors"] or r["warnings"]
    if bad or show_ok:
        head = "ERROR" if r["errors"] else ("warn " if r["warnings"] else "ok   ")
        print(f"{head} {unit['id']} [{unit['box']}] {_short(unit['file'])}")
        for e in r["errors"]:
            print(f"    error: {e}")
        for w in r["warnings"]:
            print(f"    warn:  {w}")
        if verbose and r["fit"]:
            if unit.get("max_bytes") is not None:
                print(f"    {r['fit']['bytes']} of {unit['max_bytes']} available bytes")
            print(format_fit(r["fit"], "    "))
    return r


def cmd_check(args):
    prj = _prj(args)
    n_err = n_warn = n = 0
    if args.batch:
        b, items = _batch_items(prj, args.batch)
        lang = b["lang"]
        for it in items:
            if not it.get("target"):
                continue
            n += 1
            r = _report(prj, lang, prj.unit(it["id"]), it["target"], verbose=not args.quiet,
                        show_ok=args.all)
            n_err += bool(r["errors"])
            n_warn += bool(r["warnings"]) and not r["errors"]
        empty = sum(1 for it in items if not it.get("target"))
        print(f"\n{n} checked: {n_err} with errors, {n_warn} with warnings, {empty} still empty")
    else:
        lang = _lang(prj, args)
        for g in _games(prj, args):
            cat = prj.catalog(g)
            tr = prj.translations(lang, g)
            for uid, rec in tr.items():
                u = cat["by_id"].get(uid)
                if not u:
                    continue
                if args.file and prj.bucket_of(u).lower() != args.file.lower():
                    continue
                n += 1
                if rec.get("src") != src_hash(u["source"]):
                    print(f"stale {uid}: the source text changed since translation")
                r = _report(prj, lang, u, rec["text"], verbose=not args.quiet, show_ok=args.all)
                n_err += bool(r["errors"])
                n_warn += bool(r["warnings"]) and not r["errors"]
        print(f"\n{n} checked: {n_err} with errors, {n_warn} with warnings")
    if n_err:
        sys.exit(1)


def cmd_apply(args):
    prj = _prj(args)
    b, items = _batch_items(prj, args.batch)
    lang = b["lang"]
    ok, rejected = [], 0
    for it in items:
        t = it.get("target")
        if not t:
            continue
        u = prj.unit(it["id"])
        r = check_unit(prj, lang, u, t)
        if r["errors"] and not args.force:
            rejected += 1
            print(f"not applied {u['id']}: " + "; ".join(r["errors"]))
            continue
        ok.append((u, {"text": t, "status": args.status, "note": it.get("note"), "by": args.by}))
    prj.set_translations(lang, ok)
    print(f"applied {len(ok)}, rejected {rejected}")
    if rejected:
        sys.exit(1)


# ---- single units --------------------------------------------------------------------

def cmd_show(args):
    prj = _prj(args)
    u = prj.unit(args.id)
    lang = args.lang or prj.cfg.get("default_lang")
    pl = prj.plugin(prj.game_of(u["id"]))
    print(f"{u['id']}  kind {u['kind']}  box {u['box']}  file {u['file']}  "
          f"speaker {u.get('speaker')}  used {len(u['occurrences'])}x")
    if u.get("group"):
        print(f"context: {u['group']}")
    print(f"box: {pl.boxes[u['box']]['desc']}")
    for c in _ctx(prj, lang, u, prj.translations(lang, prj.game_of(u['id'])) if lang else {}):
        print(f"  before [{c.get('speaker')}]: {c['source']!r}" + (f"  ->  {c['target']!r}" if c.get("target") else ""))
    print(f"source: {u['source']!r}")
    print(format_fit(pl.fit(u["source"], u["box"], unit=u)))
    if lang:
        rec = prj.translations(lang, prj.game_of(u["id"])).get(u["id"])
        if rec:
            print(f"{lang} ({rec.get('status')}): {rec['text']!r}")
            _report(prj, lang, u, rec["text"], show_ok=True)


def cmd_set(args):
    prj = _prj(args)
    lang = _lang(prj, args)
    u = prj.unit(args.id)
    text = args.text.replace("\\n", "\n") if args.escapes else args.text
    r = _report(prj, lang, u, text, show_ok=True)
    if r["errors"] and not args.force:
        sys.exit(1)
    prj.set_translations(lang, [(u, {"text": text, "status": args.status, "note": args.note, "by": args.by})])
    print("saved")


def cmd_status_set(args):
    prj = _prj(args)
    lang = _lang(prj, args)
    items = []
    for uid in args.ids:
        u = prj.unit(uid)
        rec = prj.translations(lang, prj.game_of(uid)).get(uid)
        if not rec:
            print(f"{uid}: not translated")
            continue
        items.append((u, {**rec, "status": args.status}))
    prj.set_translations(lang, items)
    print(f"{len(items)} set to {args.status}")


def cmd_fit(args):
    prj = _prj(args)
    game = args.game or prj.games[0]
    pl = prj.plugin(game)
    lc = prj.lang_cfg(args.lang) if args.lang else {}
    text = args.text.replace("\\n", "\n")
    boxes = [args.box] if args.box else list(pl.boxes)
    for b in boxes:
        f = pl.fit(text, b, lc)
        print(f"box {b}: {f['limit']} px per line, {f['max_lines'] or '-'} lines per page, {f['bytes']} bytes")
        for e in f["errors"]:
            print(f"  error: {e}")
        for w in f["warnings"]:
            print(f"  warn:  {w}")
        print(format_fit(f))


def cmd_find(args):
    prj = _prj(args)
    lang = args.lang or prj.cfg.get("default_lang")
    rx = re.compile(args.pattern, 0 if args.case else re.I)
    n = 0
    for g in _games(prj, args):
        cat = prj.catalog(g)
        tr = prj.translations(lang, g) if lang else {}
        for u in cat["units"]:
            rec = tr.get(u["id"])
            hay = rec["text"] if (args.target and rec) else ("" if args.target else u["source"])
            if not rx.search(hay):
                continue
            n += 1
            print(f"{u['id']} [{_short(u['file'])}] {u['source']!r}")
            if rec:
                print(f"    {lang}: {rec['text']!r}")
            if n >= args.limit:
                print("... (more, raise --limit)")
                return
    print(f"{n} found")


# ---- glossary ---------------------------------------------------------------------------

def cmd_glossary(args):
    prj = _prj(args)
    gl = prj.glossary
    lang = getattr(args, "lang", None) or prj.cfg.get("default_lang")
    if args.gcmd == "list":
        for t in gl.terms:
            if args.kind and t.get("kind") != args.kind:
                continue
            tg = gl.target(t, lang) or {}
            if args.open and tg.get("status") in ("fixed", "approved"):
                continue
            print(f"{t['term']:<28} {t.get('kind', ''):<9} {lang}: {tg.get('text', '-'):<28} "
                  f"[{tg.get('status', 'open')}] {tg.get('note', '') or t.get('note', '')}")
        print(f"{len(gl.terms)} terms")
    elif args.gcmd == "show":
        t = gl.get(args.term)
        if not t:
            raise SystemExit("not in the glossary")
        print(json.dumps(t, ensure_ascii=False, indent=1))
        g = prj.games
        n = 0
        for game in _games(prj, args):
            for u in prj.catalog(game)["units"]:
                if gl._rx(t).search(u["source"]):
                    n += 1
        print(f"occurs in {n} units")
    elif args.gcmd == "set":
        t = gl.get(args.term)
        if not t:
            t = {"term": args.term, "kind": args.kind or "term", "games": [], "targets": {}}
            gl.terms.append(t)
        if args.kind:
            t["kind"] = args.kind
        if args.games:
            t["games"] = args.games.split(",")
        if args.term_note:
            t["note"] = args.term_note
        if args.nocase:
            t["case"] = False
        if args.target is not None or args.status or args.forms is not None or args.note:
            tg = t.setdefault("targets", {}).setdefault(lang, {})
            if args.target is not None:
                tg["text"] = args.target
            if args.forms is not None:
                tg["forms"] = [x for x in args.forms.split(",") if x]
            tg["status"] = args.status or tg.get("status") or "proposed"
            if args.note:
                tg["note"] = args.note
        gl.save()
        print(json.dumps(t, ensure_ascii=False))
    elif args.gcmd == "forbid":
        gl.data["forbidden"].setdefault(lang, []).append(
            {"text": args.text, "use": args.use, "note": args.note})
        gl.save()
        print("saved")
    elif args.gcmd == "seed":
        seed_glossary(prj, args)
    elif args.gcmd == "check":
        n = 0
        for game in _games(prj, args):
            cat = prj.catalog(game)
            for uid, rec in prj.translations(lang, game).items():
                u = cat["by_id"].get(uid)
                if not u:
                    continue
                for w in gl.check(u["source"], rec["text"], lang, game):
                    n += 1
                    print(f"{uid} [{_short(u['file'])}]: {w}\n    {u['source']!r}\n    {rec['text']!r}")
        print(f"{n} glossary warnings")


STOP = {"I", "I'm", "I'll", "I've", "I'd", "OK", "Oh", "Hey", "You", "Sir", "Mr", "Mrs", "Ms",
        "Miss", "Mister", "Yes", "No", "Well", "What", "Hmm", "Huh", "Ah", "Uh", "Um", "The",
        "And", "But", "MOS", "Series", "Ma'am", "God"}
GENERIC = re.compile(r"\b(Man|Woman|Voice|Member|Person|Soldier|Crew|Girl|Boy|Kid|Old|Officer|"
                     r"Researcher|Shopkeeper|Warning|Broadcast|Intercom|Unit|Guard|Clerk|Staff|"
                     r"Assistant|Professor|Mayor|Captain|Sgt|Lt|Mr|Mrs|Ms|Dr|A|B|C|D)\b")


def _norm_term(w: str) -> str | None:
    w = re.sub(r"'s$", "", w.strip())
    if re.fullmatch(r"(?:[A-Z0-9]\.){2,}[A-Z0-9]\.?", w):
        return w if w.endswith(".") else w + "."     # acronym: A.G.W.S.
    w = w.rstrip(".…,!?")
    if not w or re.fullmatch(r"(\w)-\1", w) or len(w) <= 2 or w in STOP:
        return None
    if re.search(r"\b(No|Card No)$", w):
        w = re.sub(r"\s+No$", "", w)
    return w


def seed_glossary(prj, args):
    """Proposes glossary terms from the catalog: speaker names and frequent
    capitalised words or phrases."""
    gl = prj.glossary
    names = Counter()
    phrases = Counter()
    for game in _games(prj, args):
        for u in prj.catalog(game)["units"]:
            if u["kind"] == "speaker":
                m = re.search(r"label\(([^)]*)\)", u["source"])
                if m and m.group(1).strip():
                    names[m.group(1).strip()] += len(u["occurrences"])
                continue
            plain = re.sub(r"/\[[^\]]*\]", " ", u["source"])
            for sent in re.split(r"(?<=[.!?…])\s+|\n", plain):
                words = sent.split(" ")
                # skip the first word of a sentence: capitalised anyway
                for m in re.finditer(r"(?<=[ (\"])([A-Z][\w.'&-]*(?: (?:of |the |de )?[A-Z][\w.&'-]*)*)", " " + sent):
                    w = _norm_term(m.group(1))
                    if m.start() <= 1 or not w:
                        continue
                    phrases[w] += 1
                for m in re.finditer(r"\b([A-Z0-9][A-Z0-9.&-]{1,}[A-Z0-9.](?: [A-Z0-9][A-Z0-9.-]+)*)", sent):
                    w = _norm_term(m.group(1))
                    if w and not re.fullmatch(r"\d+(-\w)?", w):
                        phrases[w] += 1
    added = 0
    for n, c in names.most_common():
        if not gl.get(n):
            t = {"term": n, "kind": "name", "games": [], "targets": {},
                 "note": f"speaker label, {c} uses", "seeded": True}
            if not GENERIC.search(n):
                # a proper name: proposed unchanged, to be confirmed
                t["targets"] = {lang: {"text": n, "status": "proposed",
                                       "note": "Eigenname, Vorschlag: unverändert"}
                                for lang in prj.cfg.get("languages", {})}
            gl.terms.append(t)
            added += 1
    for w, c in phrases.most_common(args.top):
        if c < args.min or gl.get(w) or w in names:
            continue
        gl.terms.append({"term": w, "kind": "term", "games": [], "targets": {},
                         "note": f"{c} occurrences (seeded, check if it is a real term)", "seeded": True})
        added += 1
    gl.save()
    print(f"{added} terms proposed; review with: a2t glossary list --open")


# ---- autofill / budget / build ----------------------------------------------------------

def cmd_autofill(args):
    prj = _prj(args)
    lang = _lang(prj, args)
    gl = prj.glossary
    items = []
    for g in _games(prj, args):
        tr = prj.translations(lang, g)
        for u in prj.catalog(g)["units"]:
            if u["id"] in tr:
                continue
            plain = re.sub(r"/\[[^\]]*\]", "", u["source"])
            if u["kind"] == "speaker":
                m = re.search(r"label\(([^)]*)\)", u["source"])
                t = gl.get(m.group(1)) if m else None
                tg = gl.target(t, lang) if t else None
                if tg and tg.get("text") and tg.get("status") in ("fixed", "approved"):
                    items.append((u, {"text": u["source"].replace(f"label({m.group(1)})", f"label({tg['text']})"),
                                      "status": "reviewed", "by": "autofill"}))
            elif not re.search(r"[A-Za-z]", plain):
                items.append((u, {"text": u["source"], "status": "reviewed", "by": "autofill"}))
    if args.dry:
        for u, r in items:
            print(f"{u['id']}: {u['source']!r} -> {r['text']!r}")
    else:
        prj.set_translations(lang, items)
    print(f"{len(items)} units filled automatically")


def _encoded(prj, lang, game, min_status=None):
    pl = prj.plugin(game)
    lc = prj.lang_cfg(lang)
    cat = prj.catalog(game)
    res = {}
    skipped = 0
    order = {s: i for i, s in enumerate(STATUSES)}
    for uid, rec in prj.translations(lang, game).items():
        u = cat["by_id"].get(uid)
        if not u:
            continue
        if min_status and order.get(rec.get("status", "draft"), 0) < order[min_status]:
            continue
        r = check_unit(prj, lang, u, rec["text"])
        if r["errors"]:
            skipped += 1
            continue
        res[uid] = pl.encode(rec["text"], lc, unit=u)
    return res, skipped


def cmd_budget(args):
    prj = _prj(args)
    lang = _lang(prj, args)
    for g in _games(prj, args):
        pl = prj.plugin(g)
        cat = prj.catalog(g)
        enc, skipped = _encoded(prj, lang, g)
        sizes = pl.file_sizes(cat, enc, strip_debug=args.strip_debug)
        if "over" in sizes:
            print(f"{g}: OVER BUDGET")
            for p in sizes["over"]:
                print("  " + p)
            continue
        rows = []
        for path, info in cat["files"].items():
            new = sizes.get(path, info["size"])
            rows.append((info["max_size"] - new, path, info["size"], new, info["max_size"]))
        rows.sort()
        print(f"{g}: {len(sizes)} files changed ({skipped} translations skipped because of errors)")
        print(f"  {'file':<28}{'original':>10}{'now':>10}{'slot':>10}{'free':>10}")
        for free, path, old, new, mx in rows[:args.top]:
            print(f"  {path:<28}{old:>10}{new:>10}{mx:>10}{free:>10}")


def cmd_build(args):
    prj = _prj(args)
    lang = _lang(prj, args)
    g = args.game or prj.games[0]
    pl = prj.plugin(g)
    cat = prj.catalog(g)
    enc, skipped = _encoded(prj, lang, g, args.min_status)
    print(f"{g}/{lang}: {len(enc)} translations ({skipped} skipped because of errors)")
    files = pl.build(cat, enc, strip_debug=args.strip_debug)
    print(f"{len(files)} files changed")
    if args.out:
        out = Path(args.out)
        for path, data in files.items():
            if path.startswith("iso:"):
                p = out / path[4:]
            else:
                p = out / "data" / Path(*path.split("\\"))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        print(f"written to {out}")
    if args.src:
        if not hasattr(pl, "build_sources"):
            raise SystemExit(f"{g}: this plugin cannot rewrite sources")
        changed = pl.build_sources(cat, enc, args.src)
        print(f"{len(changed)} source files rewritten in {args.src}")
    if args.iso:
        pl.write_iso(files, args.iso)
        print(f"patched image: {args.iso}")


def cmd_pack(args):
    from . import pack as P
    prj = _prj(args)
    lang = _lang(prj, args)
    g = args.game or prj.games[0]
    enc, skipped = _encoded(prj, lang, g, args.min_status)
    out = Path(args.out) if args.out else prj.work / "packs" / f"{g}-{lang}"
    if out.exists() and any(out.iterdir()) and not (out / "language.json").exists():
        raise SystemExit(f"{out} exists and is not a language pack; choose another --out")
    import shutil
    tmp = out.with_name(out.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"{g}/{lang}: {len(enc)} translations ({skipped} skipped because of errors)")
    try:
        P.build_pack(prj, g, lang, enc, tmp, skipped=skipped)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)


def cmd_pack_apply(args):
    """Reference applier: what a launcher does with a pack and the player's disc."""
    from . import pack as P
    prj = _prj(args)
    m = P.read_pack(Path(args.pack))
    pl = prj.plugin(m["game"])
    files = P.apply_pack(pl, Path(args.pack))
    print(f"{m['game']}/{m['lang']} ({m['name']}, {m['version']}): {len(files)} files")
    if args.compare:
        enc, _ = _encoded(prj, m["lang"], m["game"])
        built = pl.build(prj.catalog(m["game"]), enc, log=lambda *a: None)
        diff = sorted(set(built) ^ set(files)) + sorted(p for p in set(built) & set(files)
                                                        if built[p] != files[p])
        print("identical to a2t build" if not diff else
              f"{len(diff)} files differ from a2t build: " + ", ".join(diff[:10]))
        if diff:
            raise SystemExit(1)
    if args.out:
        out = Path(args.out)
        for path, data in files.items():
            p = out / path[4:] if path.startswith("iso:") else out / "data" / Path(*path.split("\\"))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        print(f"written to {out}")
    if args.iso:
        pl.write_iso(files, args.iso)
        print(f"patched image: {args.iso}")


# ---- main ---------------------------------------------------------------------------------

HELP = """agent2translate (a2t): translate games with agents, with exact space checks.

Workflow for one batch:
  a2t next --lang de --file ST0010        writes a batch file with sources and context
  (fill the "target" fields)
  a2t check work/batches/de/<batch>.json  shows pixel widths, line counts, errors
  a2t apply work/batches/de/<batch>.json  stores the translations (status draft)

Helpers:
  a2t fit "Text with\\nbreaks" --box cf --lang de    how much room is there?
  a2t show <id>                           one unit with context and its fit
  a2t find "Gnosis" [--target]            how was something translated before?
  a2t glossary list|show|set|forbid|seed|check
  a2t status [--files open]               progress
  a2t budget                              bytes per script file vs. memory slot
  a2t build --game ep1 --iso out.iso      patched disc image
  a2t pack --lang de                      language pack to share (no game data)
  a2t pack-apply <pack> --compare         apply a pack to your disc, check it
"""


def main(argv=None):
    ap = argparse.ArgumentParser(prog="a2t", description="agent2translate",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP)
    ap.add_argument("--project", help="project folder (default: search upwards for a2t.json)")
    sp = ap.add_subparsers(dest="cmd")

    sp.add_parser("help")
    p = sp.add_parser("extract", help="read the game discs, write the source catalogs")
    p.add_argument("game", nargs="?")
    p.set_defaults(func=cmd_extract)

    p = sp.add_parser("status", help="progress")
    p.add_argument("--lang"); p.add_argument("--game")
    p.add_argument("--files", nargs="?", const="all", choices=["all", "open"])
    p.set_defaults(func=cmd_status)

    p = sp.add_parser("next", help="write the next batch of units to translate")
    p.add_argument("--lang"); p.add_argument("--game"); p.add_argument("--file")
    p.add_argument("--kind", choices=["dialogue", "speaker", "menu", "query"])
    p.add_argument("--count", type=int, default=40)
    p.add_argument("--review", choices=STATUSES, help="pick translated units with this status")
    p.add_argument("--stale", action="store_true", help="pick translations whose source changed")
    p.add_argument("--name")
    p.set_defaults(func=cmd_next)

    p = sp.add_parser("check", help="check a batch file, or all stored translations")
    p.add_argument("batch", nargs="?"); p.add_argument("--lang"); p.add_argument("--game")
    p.add_argument("--file"); p.add_argument("--quiet", "-q", action="store_true")
    p.add_argument("--all", action="store_true", help="also list units without problems")
    p.set_defaults(func=cmd_check)

    p = sp.add_parser("apply", help="store the translations of a batch file")
    p.add_argument("batch"); p.add_argument("--status", default="draft", choices=STATUSES)
    p.add_argument("--by", help="who translated (e.g. codex, claude, human)")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_apply)

    p = sp.add_parser("show", help="one unit with context")
    p.add_argument("id"); p.add_argument("--lang")
    p.set_defaults(func=cmd_show)

    p = sp.add_parser("set", help="store one translation")
    p.add_argument("id"); p.add_argument("text"); p.add_argument("--lang")
    p.add_argument("--status", default="draft", choices=STATUSES); p.add_argument("--note")
    p.add_argument("--by"); p.add_argument("--force", action="store_true")
    p.add_argument("--escapes", action="store_true", help="turn \\n in the argument into line breaks")
    p.set_defaults(func=cmd_set)

    p = sp.add_parser("mark", help="set the status of translated units")
    p.add_argument("status", choices=STATUSES); p.add_argument("ids", nargs="+"); p.add_argument("--lang")
    p.set_defaults(func=cmd_status_set)

    p = sp.add_parser("fit", help="measure a text in the game's boxes")
    p.add_argument("text"); p.add_argument("--box"); p.add_argument("--lang"); p.add_argument("--game")
    p.set_defaults(func=cmd_fit)

    p = sp.add_parser("find", help="search sources (or translations with --target)")
    p.add_argument("pattern"); p.add_argument("--lang"); p.add_argument("--game")
    p.add_argument("--target", action="store_true"); p.add_argument("--case", action="store_true")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_find)

    p = sp.add_parser("glossary", help="shared terminology")
    gsp = p.add_subparsers(dest="gcmd", required=True)
    q = gsp.add_parser("list"); q.add_argument("--lang"); q.add_argument("--kind")
    q.add_argument("--open", action="store_true", help="only terms without a fixed decision")
    q = gsp.add_parser("show"); q.add_argument("term"); q.add_argument("--game")
    q = gsp.add_parser("set"); q.add_argument("term"); q.add_argument("target", nargs="?")
    q.add_argument("--lang"); q.add_argument("--kind")
    q.add_argument("--status", choices=["proposed", "fixed", "approved"])
    q.add_argument("--forms", help="comma separated inflected forms that also count")
    q.add_argument("--note", help="note for this language"); q.add_argument("--term-note")
    q.add_argument("--games", help="e.g. ep1,ep2"); q.add_argument("--nocase", action="store_true")
    q = gsp.add_parser("forbid"); q.add_argument("text"); q.add_argument("--use")
    q.add_argument("--note"); q.add_argument("--lang")
    q = gsp.add_parser("seed"); q.add_argument("--game"); q.add_argument("--top", type=int, default=300)
    q.add_argument("--min", type=int, default=4)
    q = gsp.add_parser("check"); q.add_argument("--lang"); q.add_argument("--game")
    p.set_defaults(func=cmd_glossary)

    p = sp.add_parser("autofill", help="fill speaker labels from the glossary and units without words")
    p.add_argument("--lang"); p.add_argument("--game"); p.add_argument("--dry", action="store_true")
    p.set_defaults(func=cmd_autofill)

    p = sp.add_parser("budget", help="file sizes against the game's memory slots")
    p.add_argument("--lang"); p.add_argument("--game"); p.add_argument("--top", type=int, default=15)
    p.add_argument("--strip-debug", action="store_true")
    p.set_defaults(func=cmd_budget)

    p = sp.add_parser("build", help="write patched game files or a patched disc image")
    p.add_argument("--lang"); p.add_argument("--game"); p.add_argument("--out"); p.add_argument("--iso")
    p.add_argument("--min-status", choices=STATUSES)
    p.add_argument("--strip-debug", action="store_true",
                   help="blank debug-only strings (System.println) to free script memory")
    p.add_argument("--src", help="also rewrite the program texts in this C source tree "
                                 "(the port's game repository / decomp checkout)")
    p.set_defaults(func=cmd_build)

    p = sp.add_parser("pack", help="write a language pack (no game data: patches against the "
                                   "player's disc, see a2t/pack.py)")
    p.add_argument("--lang"); p.add_argument("--game")
    p.add_argument("--out", help="pack folder (default work/packs/<game>-<lang>)")
    p.add_argument("--min-status", choices=STATUSES)
    p.set_defaults(func=cmd_pack)

    p = sp.add_parser("pack-apply", help="apply a language pack to the disc (reference for launchers)")
    p.add_argument("pack")
    p.add_argument("--out"); p.add_argument("--iso")
    p.add_argument("--compare", action="store_true", help="check the result against a2t build")
    p.set_defaults(func=cmd_pack_apply)

    args = ap.parse_args(argv)
    if not args.cmd or args.cmd == "help":
        ap.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    main()
