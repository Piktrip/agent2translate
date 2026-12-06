"""Checks of one translation against its source unit."""
from __future__ import annotations

import re

from .project import Project

# "10% of" / "10 % der" is a percentage, not the space flag: no "% " right after a number
PRINTF_RE = re.compile(r"(?:(?<=\d)%(?! )|(?<=\d[ \u00a0\u202f])%(?! )|(?<!\d)(?<!\d[ \u00a0\u202f])%)[-+ #0]*\d*(?:\.\d+)?(?:hh|h|ll|l)?[diouxXcsfeEgGp%]")


def check_unit(prj: Project, lang: str, unit: dict, text: str) -> dict:
    game = prj.game_of(unit["id"])
    pl = prj.plugin(game)
    lc = prj.lang_cfg(lang)
    errors, warnings = [], []
    if not text or not text.strip():
        return {"errors": ["empty translation"], "warnings": [], "fit": None}
    fit = pl.fit(text, unit["box"], lc, unit=unit)
    errors += fit["errors"]
    warnings += fit["warnings"]

    st, tt = pl.tags(unit["source"]), pl.tags(text)
    if [n for n, _ in st] != [n for n, _ in tt]:
        errors.append("tags differ: source has " + " ".join(f"/[{n}]" for n, _ in st) +
                      ", translation has " + " ".join(f"/[{n}]" for n, _ in tt))
    else:
        for (n, a), (_, b) in zip(st, tt):
            if n in ("label", "font"):
                continue
            if a != b:
                errors.append(f"tag /[{n}({a})] must stay unchanged (found /[{n}({b})])")

    if hasattr(pl, "ctrl_codes"):
        sc, tc = pl.ctrl_codes(unit["source"]), pl.ctrl_codes(text)
        if sc != tc:
            errors.append("control codes differ: source has " + (" ".join("{%s}" % c for c in sc) or "none")
                          + ", translation has " + (" ".join("{%s}" % c for c in tc) or "none")
                          + " (keep every {..} block, in the same order)")
    sp, tp = PRINTF_RE.findall(unit["source"]), PRINTF_RE.findall(text)
    if unit.get("src") == "cstr" and sp != tp:
        errors.append("format placeholders differ: source " + (" ".join(sp) or "none")
                      + ", translation " + (" ".join(tp) or "none") + " (keep them, in the same order)")

    src_nl = unit["source"].count("\n")
    if unit["kind"] in ("menu",) and text.count("\n") != src_nl:
        errors.append(f"menu items: the source has {src_nl + 1} lines, the translation {text.count(chr(10)) + 1}")
    if unit["source"].endswith("\n") != text.endswith("\n"):
        warnings.append("the source " + ("ends" if unit["source"].endswith("\n") else "does not end")
                        + " with a line break; keep it that way")
    if unit["source"].startswith(" ") != text.startswith(" "):
        warnings.append("leading space differs from the source")

    if fit["lines"] and unit["box"] in ("cf", "scene", "query"):
        n = len(fit["lines"])
        src_n = unit.get("source_lines") or n
        mx = fit["max_lines"]
        if mx and n > mx and src_n <= mx:
            warnings.append(f"{n} lines: more than the {mx} lines of one page (original: {src_n})")
        elif n > src_n:
            warnings.append(f"{n} lines (original: {src_n})")

    if text == unit["source"] and re.search(r"[A-Za-z]{3}", re.sub(r"/\[[^\]]*\]", "", text)) \
            and unit["kind"] != "speaker":
        warnings.append("identical to the source text")
    warnings += prj.glossary.check(unit["source"], text, lang, game)
    if unit["kind"] == "speaker":
        m = re.search(r"label\(([^)]*)\)", unit["source"])
        mt = re.search(r"label\(([^)]*)\)", text)
        if m and mt:
            t = prj.glossary.get(m.group(1))
            tg = prj.glossary.target(t, lang) if t else None
            if tg and tg.get("text") and mt.group(1) != tg["text"]:
                warnings.append(f"glossary: speaker '{m.group(1)}' is '{tg['text']}'")
    return {"errors": errors, "warnings": warnings, "fit": fit}


def format_fit(fit: dict, indent: str = "  ") -> str:
    if not fit or not fit["lines"]:
        return ""
    out = []
    lim = fit["limit"]
    for i, (w, line) in enumerate(fit["lines"], 1):
        mark = "!" if w >= lim else " "
        free = lim - w
        out.append(f"{indent}{i:>2} {mark}{w:>4} px (free {free:>4}) | {line}")
    return "\n".join(out)
