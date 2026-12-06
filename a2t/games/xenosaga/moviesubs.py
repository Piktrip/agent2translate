"""Find burned-in captions on the Episode I US disc.

    python3 -m a2t.games.xenosaga.moviesubs detect --jobs 6
    python3 -m a2t.games.xenosaga.moviesubs report

Run from the repository root. Only movie/mpeg2 PSS files are scanned, not
the texture movies under yamamoto/mv.
Requires Pillow, ffmpeg, ffprobe and Tesseract with eng. The PSS and luma spool
are temporary and live under projects/xenosaga/work/ep1/movies alongside the
persistent output. Nothing from the disc is embedded in this module.

Translation keys are "MOVIE:index", zero-based in the source JSON's movie list
(the same index as in the crop filename). Keep that source JSON while translating:
reordering or re-detecting lines may change the indexes. See write_pack().
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from itertools import groupby
from multiprocessing import get_context
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING, BinaryIO, Iterable, Mapping

from .disc import Disc
from . import text as T

if TYPE_CHECKING:
    from PIL import Image

FORMAT = "a2t-movie-subs"
VERSION = 1
DETECTOR = 5  # Separate from the exchange format. Bump when checkpoints are stale.
FPS = "30000/1001"
WIDTH, HEIGHT = 512, 448
BAND_TOP, BAND_HEIGHT = 340, 60
FRAME_BYTES = WIDTH * BAND_HEIGHT
ROW_TOPS = (347 - BAND_TOP, 373 - BAND_TOP)
PROFILE_HEIGHT = 21
ROW_HEIGHT = 26
BASELINE = 360 - 347
LOW_CONFIDENCE = 80
MOVIE_PATH = re.compile(r"movie\\mpeg2\\([a-z0-9_]+)\.pss\Z", re.I)
THRESHOLD = [0] * 225 + [255] * 31
CONTRAST = [0] * 78 + [255] * 178
RELAXED_WHITE = [0] * 192 + [255] * 64
RELAXED_CONTRAST = [0] * 42 + [255] * 214
OCR_ENV = {**os.environ, "OMP_THREAD_LIMIT": "1"}


def _document(movies: dict) -> dict:
    return {"format": FORMAT, "version": VERSION, "fps": FPS, "movies": movies}


def _write_json(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8",
                                     suffix=".tmp", delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
            tmp.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def line_key(movie: str, index: int) -> str:
    """Return the key used by write_pack() and printed by report."""
    return f"{movie}:{index}"


def read_source(source: Path | str) -> dict:
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    if any(doc.get(field) != value for field, value in _document({}).items()
           if field != "movies"):
        raise ValueError("unsupported movie subtitle format, version or frame rate")
    return doc


_TEXT_BYTES = re.compile(rb'(?:[\x20-\x22\x24-\x7e\n]|##|#[0-9a-fA-F]{2}|[\xa1-\xfe]{2})+')
MAX_TEXT_BYTES = 1024  # pc_movie_subs.c


def valid_text(raw: bytes) -> bool:
    """The port accepts printable text, escapes, EUC pairs and LF, not commands."""
    return bool(raw.strip() and _TEXT_BYTES.fullmatch(raw))


def row_width(row: bytes, font: T.Font) -> int:
    """Measure a validated row as xglFontGetStringWidth does with the movie prefix."""
    # movieCaptionControl enables proportional ASCII and EUC and sets the
    # default bound for glyphs without metrics to 8 (a 9 px advance).
    return sum(font.code_width(u[1], u[2], default_width=8)
               for u in T.units(row, evt_tags=False))


def write_pack(source: Path | str, translations: Mapping[str, bytes],
               output: Path | str, *, texts: Mapping[str, str] | None = None) -> Path:
    """Write port-format movies.json from subs.json and encoded translations.

    Keys are MOVIE:index (zero-based). Omitted keys leave the original caption
    untouched. Unknown keys raise rather than silently dropping a translation.
    Bytes are already game encoded, with LF between rows and no terminator.
    Optional texts supplies the informational Unicode translations, particularly
    useful with custom font escapes. Otherwise the game's decoder supplies it.
    """
    doc = read_source(source)
    movies = {}
    seen = set()
    for movie, entries in doc["movies"].items():
        lines = []
        for i, entry in enumerate(entries):
            key = line_key(movie, i)
            if key not in translations:
                continue
            data = translations[key]
            if not isinstance(data, bytes) or not data or b"\0" in data:
                raise ValueError(f"{key}: expected nonempty, unterminated game text bytes")
            seen.add(key)
            text = (texts or {}).get(key)
            if text is None:
                text = T.decode(data)
            lines.append({**{k: entry[k] for k in ("start", "end", "box")},
                          "data": data.hex(), "text": text})
        if lines:
            movies[movie] = lines
    if unknown := translations.keys() - seen:
        raise ValueError(f"unknown translation keys: {', '.join(sorted(unknown))}")
    path = Path(output)
    _write_json(path, _document(movies))
    return path


def edge_mask(im: Image.Image, relaxed: bool = False) -> Image.Image:
    """Near-white faces casting a shadow down/right (no wrapped edge pixels)."""
    from PIL import ImageChops

    shifted = im.crop((2, 2, im.width + 2, im.height + 2))
    contrast = ImageChops.subtract(im, shifted).point(
        RELAXED_CONTRAST if relaxed else CONTRAST)
    mask = ImageChops.darker(im.point(RELAXED_WHITE if relaxed else THRESHOLD), contrast)
    mask.paste(0, (im.width - 2, 0, im.width, im.height))
    mask.paste(0, (0, im.height - 2, im.width, im.height))
    return mask


@dataclass(frozen=True)
class Row:
    window: tuple[int, int]
    bits: int
    count: int
    offset: int = 0


def _bits(im: Image.Image) -> int:
    # Each white byte has eight set bits. Avoid per-pixel Python iteration.
    return int.from_bytes(im.tobytes(), "little")


def _row_candidate(strip: Image.Image, offset: int = 0) -> Row | None:
    from PIL import Image

    # The font has a common shadowed baseline. Look for glyphs grouped around
    # the center there, not the bounding rectangle of all bright scene pixels.
    cols = strip.crop((0, offset + BASELINE, WIDTH, offset + BASELINE + 4)).resize(
        (WIDTH, 1), Image.Resampling.BOX).tobytes()
    groups = []
    for hit in re.finditer(rb"[^\x00]", cols):
        x = hit.start()
        if not groups or x - groups[-1][-1] > 21:
            groups.append([])
        groups[-1].append(x)
    best = None
    for group in groups:
        left, right = group[0], group[-1] + 1
        span = right - left
        if not 10 <= span <= WIDTH - 6 or abs(left + right - WIDTH) > 25:
            continue
        if len(group) < max(7, span * .24):
            continue
        left, right = max(0, left - 5), min(WIDTH, right + 5)
        line = strip.crop((left, offset, right, offset + PROFILE_HEIGHT))
        profile = line.resize((1, PROFILE_HEIGHT), Image.Resampling.BOX).tobytes()
        base = profile[BASELINE:BASELINE + 4]
        peak = max(profile[BASELINE + 1:BASELINE + 3])
        if peak < 29 or peak < 1.12 * max(profile[:BASELINE]):
            continue
        if peak < 1.15 * max(profile[BASELINE + 3:]):
            continue
        # A long sloping armor edge can cross the baseline too. It has no
        # ink in the body of the letters. Still allow a short punctuation row.
        if max(profile[7:11]) < .18 * peak and span > 28:
            continue
        if sum(profile[BASELINE + 5:]) > 1.05 * sum(base):
            continue
        bit_image = Image.new("L", strip.size)
        bit_image.paste(line, (left, offset))
        bits = _bits(bit_image)
        row = Row((left, right), bits, bits.bit_count(), offset)
        if best is None or row.count > best.count:
            best = row
    return best


@dataclass(frozen=True)
class Signature:
    rows: tuple[Row | None, ...]
    masks: tuple[int, ...]


def _strips(mask: Image.Image) -> tuple[Image.Image, ...]:
    return tuple(mask.crop((0, top, WIDTH, top + ROW_HEIGHT)) for top in ROW_TOPS)


def signature(im: Image.Image) -> Signature:
    strips = _strips(edge_mask(im))
    rows = tuple(map(_row_candidate, strips))
    if rows[0] is None:
        # Two-line location cards also use the subtitle font, but are more
        # tightly spaced and sit slightly lower than the dialogue template.
        upper = _row_candidate(strips[0], 5)
        if upper is not None and (lower := _row_candidate(strips[1], 2)) is not None:
            rows = upper, lower
    return Signature(rows, tuple(map(_bits, strips)))


def _overlap(row: Row, mask: int) -> float:
    return (row.bits & mask).bit_count() / row.count


def _matches(old: Signature, new: Signature) -> bool:
    for old_row, new_row, old_mask, new_mask in zip(old.rows, new.rows, old.masks, new.masks):
        if old_row is not None and _overlap(old_row, new_mask) < .64:
            return False
        if new_row is not None and _overlap(new_row, old_mask) < .64:
            return False
    return True


@dataclass
class Interval:
    start: int
    end: int
    anchor: Signature
    samples: list[tuple[int, float]]


def _quality(anchor: Signature, current: Signature) -> float:
    return min((_overlap(row, mask) for row, mask in zip(anchor.rows, current.masks)
                if row is not None), default=0.0)


def intervals(frames: Iterable[Signature]) -> Iterable[Interval]:
    """Segment every decoded frame, including immediate caption-to-caption cuts.

    Duration is a rejection filter only. It never rounds accepted boundaries.
    Compare the current frame to the run's anchor as well as the previous frame
    so gradual background motion does not accumulate into a different caption.
    """
    active = None
    previous = None
    for n, sig in enumerate(frames):
        if active and not (_matches(active.anchor, sig)
                           or (_matches(previous, sig) and _quality(active.anchor, sig) > .52)):
            if active.end - active.start >= 3:
                yield active
            active = None
        if active is None and any(sig.rows):
            active = Interval(n, n, sig, [])
        if active:
            active.end = n + 1
            q = _quality(active.anchor, sig)
            active.samples.append((n, q))
            # Prefer the first geometrically complete, clean signature.
            if n - active.start < 5 and all(not row or _overlap(row, mask) >= .64
                                          for row, mask in zip(active.anchor.rows, sig.masks)):
                if sum(r.count for r in sig.rows if r) > sum(
                        r.count for r in active.anchor.rows if r):
                    active.anchor = sig
        previous = sig
    if active and active.end - active.start >= 3:
        yield active


def _probe(path: Path) -> None:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height,r_frame_rate", "-of", "json", str(path)],
        check=True, stdout=subprocess.PIPE,
    )
    streams = json.loads(probe.stdout)["streams"]
    expected = ("mpeg2video", WIDTH, HEIGHT)
    if (not streams or tuple(streams[0][k] for k in ("codec_name", "width", "height")) != expected
            or streams[0]["r_frame_rate"] not in (FPS, "30/1")):
        raise ValueError("expected 512x448 MPEG-2 at 30000/1001 or 30 fps")
    # A few short clips declare 30/1. Keep their native frame indexes, too.
    # The format's nominal fps is not used to convert any boundary to frames.


def _scan(path: Path, spool: BinaryIO) -> tuple[list[Interval], int]:
    from PIL import Image

    _probe(path)
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "1",
        "-i", str(path), "-map", "0:v:0", "-filter_threads", "1",
        "-vf", f"crop={WIDTH}:{BAND_HEIGHT}:0:{BAND_TOP},format=gray",
        "-fps_mode", "passthrough", "-f", "rawvideo", "-c:v", "rawvideo",
        "-threads", "1", "pipe:1",
    ]
    n_frames = 0

    def frames(stream: BinaryIO) -> Iterable[Signature]:
        nonlocal n_frames
        while raw := stream.read(FRAME_BYTES):
            if len(raw) != FRAME_BYTES:
                raise ValueError("truncated raw frame from ffmpeg")
            spool.write(raw)
            n_frames += 1
            yield signature(Image.frombytes("L", (WIDTH, BAND_HEIGHT), raw))

    with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
        try:
            spans = list(intervals(frames(proc.stdout)))
        except BaseException:
            proc.kill()
            raise
        if proc.wait():
            raise subprocess.CalledProcessError(proc.returncode, command)
    if not n_frames:
        raise ValueError("decoded no video frames")
    return spans, n_frames


def _read_frame(spool: BinaryIO, n: int) -> Image.Image:
    from PIL import Image

    spool.seek(n * FRAME_BYTES)
    return Image.frombytes("L", (WIDTH, BAND_HEIGHT), spool.read(FRAME_BYTES))


def _same_caption(a: Signature, b: Signature) -> bool:
    for ar, br in zip(a.rows, b.rows):
        if ar is None or br is None:
            if ar is not br:
                return False
        else:
            small, large = sorted((_overlap(ar, br.bits), _overlap(br, ar.bits)))
            if small < .55 and not (small >= .25 and large >= .82
                                    and all(abs(x - y) <= 6 for x, y in zip(ar.window, br.window))):
                return False
    return True


def _transient_row(before: Interval, middle: Interval, after: Interval) -> bool:
    """A sparse scene edge sometimes crosses the unused baseline for a few frames."""
    if middle.end - middle.start > 6 or after.start - before.end > 16:
        return False
    has_extra = False
    for a, b, c in zip(before.anchor.rows, middle.anchor.rows, after.anchor.rows):
        if a is None and c is None:
            if b is not None:
                # Row windows include five pixels of horizontal padding on either side.
                width = max(1, b.window[1] - b.window[0] - 10)
                if b.count / 8 > 2.1 * width:
                    return False
                has_extra = True
        elif not all((a, b, c)) or min(_overlap(a, b.bits), _overlap(b, a.bits),
                                      _overlap(a, c.bits), _overlap(c, a.bits)) < .80:
            return False
    return has_extra


def _refine(spool: BinaryIO, spans: list[Interval], frames: int) -> list[Interval]:
    """Recheck noisy cuts against the glyphs, without inferring any timing from OCR."""
    from PIL import Image, ImageChops, ImageStat

    def support(span: Interval, n: int) -> float:
        mask = edge_mask(_read_frame(spool, n), relaxed=True)
        return min(_overlap(row, _bits(strip))
                   for row, strip in zip(span.anchor.rows, _strips(mask)) if row)

    def fade_strength(span: Interval, n: int) -> tuple[float, float]:
        frame = _read_frame(spool, n)
        delta = ImageChops.subtract(frame, frame.crop((2, 2, WIDTH + 2, BAND_HEIGHT + 2)))
        scores = []
        for row, strip in zip(span.anchor.rows, _strips(delta)):
            if row:
                mask = Image.frombytes("L", strip.size,
                                       row.bits.to_bytes(WIDTH * ROW_HEIGHT, "little"))
                stat = ImageStat.Stat(strip, mask)
                hist = stat.h[0:256]
                scores.append((stat.mean[0], sum(hist[4:]) / sum(hist)))
        return min(s[0] for s in scores), min(s[1] for s in scores)

    def follow_fade(span: Interval, edge: int, step: int, limit: int) -> int:
        # Dialogue normally hard-cuts. For a fading title, allow a dimmer
        # mask only when the same shadow pattern tapers over multiple frames.
        n = edge + step
        if not (0 <= n < frames and 0 <= edge - 2 * step < frames and
                span.start <= edge - 2 * step < span.end and (limit - n) * step > 0):
            return edge
        a = fade_strength(span, edge - 2 * step)[0]
        b = fade_strength(span, edge - step)[0]
        c = fade_strength(span, edge)[0]
        d, coverage = fade_strength(span, n)
        if not (a >= b - 1 and b > c + 1 and c > d + 1 and d >= .45 * c
                and coverage >= .70):
            return edge
        while (limit - n) * step > 0:
            strength, coverage = fade_strength(span, n)
            if strength < 5 or coverage < .55:
                break
            edge, n = n, n + step
        return edge

    merged: list[Interval] = []
    for i, span in enumerate(spans):
        if 0 < i < len(spans) - 1:
            left, right = spans[i - 1], spans[i + 1]
            if (_transient_row(left, span, right)
                    and all(max(support(left, n), support(right, n)) >= .64
                            for n in range(left.end, right.start))):
                continue
        prev = merged[-1] if merged else None
        if (prev and span.start - prev.end <= 16 and _same_caption(prev.anchor, span.anchor)
                and all(max(support(prev, n), support(span, n)) >= .64
                        for n in range(prev.end, span.start))):
            # Keep the more complete template, even if a dimmer part of a
            # fade lasted longer.
            new_count = sum(r.count for r in span.anchor.rows if r)
            old_count = sum(r.count for r in prev.anchor.rows if r)
            if new_count > old_count:
                prev.anchor = span.anchor
            if new_count > old_count * 1.25:
                prev.samples = span.samples
            elif old_count <= new_count * 1.25:
                prev.samples.extend(span.samples)
            prev.end = span.end
        else:
            merged.append(span)
    for i, span in enumerate(merged):
        left = merged[i - 1].end if i else 0
        right = merged[i + 1].start if i + 1 < len(merged) else frames
        # Probe each neighboring frame, not just the gap endpoints. Stops
        # at the first missing caption and does not eat adjacent subtitles.
        while span.start > left and support(span, span.start - 1) >= .64:
            span.start -= 1
        while span.end < right and support(span, span.end) >= .64:
            span.end += 1
        span.start = follow_fade(span, span.start, -1, left - 1)
        span.end = follow_fade(span, span.end - 1, 1, right) + 1
    return merged


def _median(a: Image.Image, b: Image.Image, c: Image.Image) -> Image.Image:
    from PIL import ImageChops

    return ImageChops.darker(ImageChops.lighter(a, b),
                             ImageChops.lighter(ImageChops.darker(a, b), c))


def _sample(spool: BinaryIO, span: Interval) -> tuple[Image.Image, Image.Image, Image.Image]:
    from PIL import ImageChops

    # Pick three good frames from separated parts of the run. The median
    # suppresses moving highlights, while the retained crop is a real frame.
    peak = max(q for _, q in span.samples)
    clean = [s for s in span.samples if s[1] >= peak * .85]
    samples_in = clean if len(clean) >= 3 else span.samples
    thirds = [samples_in[i * len(samples_in) // 3:(i + 1) * len(samples_in) // 3]
              for i in range(3)]
    def best(part):
        mid = part[len(part) // 2][0]
        return max(part, key=lambda x: (x[1], -abs(x[0] - mid)))
    samples = [best(part) for part in thirds]
    images = [_read_frame(spool, n) for n, _ in samples]
    minimum = ImageChops.darker(images[0], ImageChops.darker(images[1], images[2]))
    return _median(*images), minimum, images[max(range(3), key=lambda i: samples[i][1])]


def _ink(im: Image.Image, anchor: Signature, white: int = 229) -> Image.Image:
    from PIL import Image, ImageChops, ImageFilter

    # Reconstitute the glyph face near contrast edges. Select only the rows and
    # horizontal extent of the caption hypothesis, not surrounding highlights.
    strokes = edge_mask(im).filter(ImageFilter.MaxFilter(5))
    full = ImageChops.darker(strokes, im.point([0] * white + [255] * (256 - white)))
    ink = Image.new("L", im.size)
    for top, row in zip(ROW_TOPS, anchor.rows):
        if row:
            left, right = row.window
            y = top + row.offset
            extent = (left, y + 2, right, y + PROFILE_HEIGHT)
            ink.paste(full.crop(extent), extent[:2])
            if row.offset == 5:
                # The upper row of a location card may have decorative
                # dashes outside the baseline projection.
                for x0, x1 in ((max(0, left - 24), left),
                               (right, min(WIDTH, right + 24))):
                    dashes = (x0, y + 8, x1, y + 13)
                    ink.paste(full.crop(dashes), dashes[:2])
    return ink


def _read_tsv(tsv: str) -> tuple[str, float]:
    words = []
    for item in tsv.splitlines()[1:]:
        fields = item.split("\t", 11)
        if len(fields) == 12 and fields[0] == "5" and fields[11].strip():
            words.append((tuple(fields[2:5]), fields[11].strip(), float(fields[10])))
    raw = "\n".join(" ".join(w[1] for w in line)
                    for _, line in groupby(words, key=lambda w: w[0]))
    conf = sum(w[2] for w in words) / len(words) if words else 0
    return raw, round(max(conf, 0), 1)


def _clean(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        # Keep punctuation that could be intentional. Only drop obvious OCR
        # artifacts at the edges, not apostrophes, ellipses or em dashes.
        clean = re.sub(r"^[|_~`=<>\\¥]+|[|_~`=<>\\¥]+$", "", line.strip()).strip()
        if clean:
            lines.append(clean)
    return "\n".join(lines)


def _tesseract(im: Image.Image, mode: int) -> tuple[str, float]:
    from PIL import Image, ImageOps

    # PGM keeps stdin binary simple without creating extra crop files.
    scale = im.resize((im.width * 4, im.height * 4), Image.Resampling.LANCZOS)
    bordered = ImageOps.expand(scale, 24, fill=255)
    pgm = f"P5\n{bordered.width} {bordered.height}\n255\n".encode() + bordered.tobytes()
    proc = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng",
                           "--psm", str(mode), "tsv"], input=pgm,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=OCR_ENV, check=True)
    return _read_tsv(proc.stdout.decode("utf-8"))


def _ocr(ink: Image.Image, minimum: Image.Image, span: Interval) -> tuple[str, str, float, list[int]]:
    from PIL import ImageChops

    face = ink.getbbox()
    if not face:
        raise ValueError("subtitle hypothesis lost all ink")
    # Approximate the measured down/right outline (two pixels beyond the
    # white face), then add the port contract's four-pixel padding.
    x0, y0, x1, y1 = face
    box = [max(0, x0 - 4), max(0, BAND_TOP + y0 - 4),
           min(WIDTH, x1 + 6), min(HEIGHT, BAND_TOP + y1 + 6)]
    raw, conf = _tesseract(ImageChops.invert(ink.crop(face)), 6)
    row_count = sum(r is not None for r in span.anchor.rows)
    if conf < 89 or len(raw.splitlines()) != row_count:
        # Alternative threshold per row also helps recover small punctuation
        # that may not itself have enough contrast for the edge mask.
        parts = []
        min_ink = _ink(minimum, span.anchor)
        soft_ink = _ink(minimum, span.anchor, white=209)
        for top, row in zip(ROW_TOPS, span.anchor.rows):
            if row:
                left, right = row.window
                y = top + row.offset
                rect = (left, y, right, y + PROFILE_HEIGHT)
                text, quality = _tesseract(ImageChops.invert(ink.crop(rect)), 7)
                if quality < 89:
                    alt, alt_q = _tesseract(ImageChops.invert(min_ink.crop(rect)), 7)
                    if alt_q > quality:
                        text, quality = alt, alt_q
                if quality < 80:
                    alt, alt_q = _tesseract(ImageChops.invert(soft_ink.crop(rect)), 7)
                    if alt_q > quality:
                        text, quality = alt, alt_q
                parts.append((text, quality))
        weights = [max(1, len(t.split())) for t, _ in parts]
        score = sum(q * w for (_, q), w in zip(parts, weights)) / sum(weights)
        if (len(raw.splitlines()) != row_count and all(t for t, _ in parts)
                or score > conf):
            raw = "\n".join(t for t, _ in parts)
            conf = round(score, 1)
    return _clean(raw), raw, conf, box


def _sheets(folder: Path, movie: str, crops: list[tuple[Path, dict]]) -> None:
    from PIL import Image, ImageDraw

    columns = 2
    cell_w, cell_h = WIDTH, BAND_HEIGHT + 22
    sheet = Image.new("L", (columns * cell_w, cell_h * max(
        1, (len(crops) + columns - 1) // columns)), 32)
    draw = ImageDraw.Draw(sheet)
    if not crops:
        draw.text((8, 8), f"{movie} - no captions detected", fill=255)
    for i, (path, entry) in enumerate(crops):
        x, y = (i % columns) * cell_w, (i // columns) * cell_h
        with Image.open(path) as crop:
            sheet.paste(crop, (x, y + 20))
        x0, y0, x1, y1 = entry["box"]
        draw.rectangle((x + x0, y + 20 + y0 - BAND_TOP,
                        x + x1 - 1, y + 20 + y1 - BAND_TOP - 1), outline=190)
        draw.text((x + 4, y + 2), f'{movie}:{i}   {entry["start"]}..{entry["end"]} '
                  f'(exclusive)   OCR {entry["confidence"]:.0f}', fill=255)
    sheet.save(folder / f"{movie}.png")


def _detect_movie(iso: str, archive_path: str, movie: str, work: Path,
                  disc_identity: dict) -> tuple[int, int]:
    with tempfile.TemporaryDirectory(prefix=f".{movie}-", dir=work) as directory:
        temp = Path(directory)
        pss = temp / "input.pss"
        disc = Disc(iso)
        with disc.f:
            pss.write_bytes(disc.read(archive_path))
        with (temp / "band.raw").open("w+b") as spool:
            spans, frame_count = _scan(pss, spool)
            pss.unlink()
            crops = []
            entries = []
            for span in _refine(spool, spans, frame_count):
                median, minimum, best = _sample(spool, span)
                ink = _ink(median, span.anchor)
                if not ink.getbbox():
                    continue
                source, raw, conf, box = _ocr(ink, minimum, span)
                if span.end - span.start < 12 and conf < 65:
                    # Brief armor/hard-cut artifacts can satisfy the per-frame
                    # geometry. The real short title card reads confidently.
                    continue
                index = len(entries)
                entry = {"start": span.start, "end": span.end, "box": box,
                         "source": source, "ocr_raw": raw, "confidence": conf}
                path = temp / f"{movie}_{index}.png"
                best.save(path)
                crops.append((path, entry))
                entries.append(entry)
            _sheets(temp, movie, crops)
        marker = work / "state" / f"{movie}.json"
        marker.unlink(missing_ok=True)
        for old in (work / "crops").glob(f"{movie}_*.png"):
            old.unlink()
        for path, _ in crops:
            path.replace(work / "crops" / path.name)
        (temp / f"{movie}.png").replace(work / "sheets" / f"{movie}.png")
        _write_json(marker,
                    {"detector": DETECTOR, "disc": disc_identity, "frames": frame_count,
                     "entries": entries})
    return len(entries), frame_count


def _checkpoint(work: Path, movie: str, disc_identity: dict) -> dict | None:
    try:
        state = json.loads((work / "state" / f"{movie}.json").read_text(encoding="utf-8"))
        if (state["detector"] == DETECTOR and state["disc"] == disc_identity
                and (work / "sheets" / f"{movie}.png").is_file()
                and all((work / "crops" / f"{movie}_{i}.png").is_file()
                        for i, _ in enumerate(state["entries"]))):
            return state
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _detect(project: Path, work: Path, movie: str | None, jobs: int, force: bool) -> int:
    if jobs < 1:
        raise ValueError("--jobs must be positive")
    cfg = json.loads((project / "a2t.local.json").read_text(encoding="utf-8"))
    iso = (project / Path(cfg["games"]["ep1"]["iso"]).expanduser()).resolve(strict=True)
    stat = iso.stat()
    disc_identity = {"path": str(iso), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    disc = Disc(str(iso))
    with disc.f:
        archives = {m[1].upper(): entry for entry in disc.list(".pss")
                    if (m := MOVIE_PATH.fullmatch(entry.path))}
    paths = {name: entry.path for name, entry in archives.items()}
    if not paths:
        raise ValueError("no movie\\mpeg2 PSS files on the configured disc")
    if movie:
        movie = Path(movie).stem.upper()
        if movie not in paths:
            raise ValueError(f"unknown movie {movie!r}")
    for child in ("crops", "sheets", "state"):
        (work / child).mkdir(parents=True, exist_ok=True)
    states = {name: _checkpoint(work, name, disc_identity) for name in paths}
    names = [name for name in sorted(paths) if movie is None or name == movie]
    todo = sorted((name for name in names if force or states[name] is None),
                  key=lambda name: archives[name].stored, reverse=True)
    print(f"{len(todo)} to scan, {len(names) - len(todo)} already done", flush=True)
    failed = []
    start = time.monotonic()
    if todo:
        for tool in ("ffmpeg", "ffprobe", "tesseract"):
            if not shutil.which(tool):
                raise ValueError(f"required program not found: {tool}")
        langs = subprocess.run(["tesseract", "--list-langs"], check=True,
                               stdout=subprocess.PIPE, text=True)
        if "eng" not in langs.stdout.splitlines():
            raise ValueError("Tesseract does not have eng language data")
        with ProcessPoolExecutor(max_workers=min(jobs, len(todo)), mp_context=get_context("spawn")) as pool:
            futures = {pool.submit(_detect_movie, str(iso), paths[name], name, work,
                                   disc_identity): name for name in todo}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    count, frames = future.result()
                    states[name] = _checkpoint(work, name, disc_identity)
                    print(f"{name}: {count} captions, {frames} frames", flush=True)
                except Exception as exc:
                    failed.append(name)
                    states[name] = _checkpoint(work, name, disc_identity)
                    print(f"{name}: {exc}", file=sys.stderr, flush=True)
    movies = {name: state["entries"] for name, state in sorted(states.items())
              if state is not None and state["entries"]}
    _write_json(work / "subs.json", _document(movies))
    print(f"{sum(s is not None for s in states.values())}/{len(paths)} scanned, "
          f"{len(failed)} failed in {time.monotonic() - start:.1f}s")
    return bool(failed)


def _report(work: Path, threshold: float) -> None:
    doc = json.loads((work / "subs.json").read_text(encoding="utf-8"))
    movies = doc["movies"]
    lines = [(movie, i, entry) for movie, entries in movies.items()
             for i, entry in enumerate(entries)]
    low = [(movie, i, e) for movie, i, e in lines if e["confidence"] < threshold]
    print(f"{len(movies)} movies with captions, {len(lines)} captions, "
          f"{len(low)} below OCR confidence {threshold:g}")
    for movie, i, entry in low:
        print(f'{line_key(movie, i)}  frames {entry["start"]}..{entry["end"]} '
              f'(exclusive)  confidence {entry["confidence"]:g}  crops/{movie}_{i}.png')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    detect = sub.add_parser("detect", help="scan the US Episode I disc")
    detect.add_argument("--movie", help="movie basename, e.g. 1003B2")
    detect.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    detect.add_argument("--force", action="store_true", help="ignore completed checkpoints")
    report = sub.add_parser("report", help="list counts and review candidates")
    report.add_argument("--threshold", type=float, default=LOW_CONFIDENCE)
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parents[3] / "projects" / "xenosaga"
    work = project / "work" / "ep1" / "movies"
    try:
        if args.command == "detect":
            return _detect(project, work, args.movie, args.jobs, args.force)
        _report(work, args.threshold)
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"moviesubs: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
