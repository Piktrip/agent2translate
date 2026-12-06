"""Movie subtitle tests. All raster and text fixtures are synthetic."""
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image, ImageDraw

from a2t.games.xenosaga import moviesubs as m


def raster(first=False, second=False, shift=0):
    """Make glyph-like components with the caption font's baseline."""
    im = Image.new("L", (m.WIDTH, m.BAND_HEIGHT), 35)
    draw = ImageDraw.Draw(im)
    for show, y in ((first, 14), (second, 40)):
        if show:
            for x in range(227 + shift, 286 + shift, 12):
                draw.rectangle((x, y, x + 2, y + 8), fill=255)
                draw.rectangle((x + 5, y + 2, x + 6, y + 7), fill=255)
                draw.rectangle((x, y + 7, x + 7, y + 8), fill=255)
    return im


class Detection(unittest.TestCase):
    def test_bright_horizontal_scene_edge_is_not_a_caption(self):
        im = raster()
        ImageDraw.Draw(im).polygon([(200, 19), (330, 23), (258, 22)], fill=255)
        self.assertEqual(m.signature(im).rows, (None, None))

    def test_two_row_location_card_at_alternate_baselines(self):
        im = raster()
        im.paste(raster(True).crop((0, 10, m.WIDTH, 27)), (0, 15))
        im.paste(raster(False, True).crop((0, 36, m.WIDTH, 53)), (0, 38))
        sig = m.signature(im)
        self.assertEqual([row.offset if row else None for row in sig.rows], [5, 2])
        self.assertIsNotNone(m._ink(im, sig).getbbox())

    def test_direct_replacement_when_only_second_row_changes(self):
        blank, one, two = map(m.signature, (raster(), raster(True), raster(True, True)))
        spans = list(m.intervals([blank] * 2 + [one] * 5 + [two] * 4 + [blank] * 2))
        self.assertEqual([(s.start, s.end) for s in spans], [(2, 7), (7, 11)])

    def test_first_and_last_frame_are_kept(self):
        spans = list(m.intervals([m.signature(raster(True))] * 5))
        self.assertEqual([(s.start, s.end) for s in spans], [(0, 5)])

    def test_refine_rejoins_real_shape_but_does_not_fill_a_blank(self):
        full, blank = raster(True), raster()
        weak = full.point([min(i, 217) for i in range(256)])
        self.assertFalse(any(m.signature(weak).rows))
        frames = [full] * 4 + [weak] + [full] * 4 + [blank] + [full] * 4
        spans = list(m.intervals(map(m.signature, frames)))
        self.assertEqual([(s.start, s.end) for s in spans], [(0, 4), (5, 9), (10, 14)])
        refined = m._refine(BytesIO(b"".join(im.tobytes() for im in frames)), spans, len(frames))
        self.assertEqual([(s.start, s.end) for s in refined], [(0, 9), (10, 14)])

    def test_refine_follows_a_fading_glyph_mask(self):
        im = raster(True)
        levels = [35, 50, 80, 110, 150, 185, 218, 245, 255, 255, 255, 243,
                  211, 170, 135, 95, 55, 35]
        frames = [im.point([min(i, level) for i in range(256)]) for level in levels]
        spans = list(m.intervals(map(m.signature, frames)))
        self.assertEqual([(s.start, s.end) for s in spans], [(7, 12)])
        spool = BytesIO(b"".join(frame.tobytes() for frame in frames))
        refined = m._refine(spool, spans, len(frames))
        self.assertEqual([(s.start, s.end) for s in refined], [(1, 17)])

    def test_refine_ignores_a_sparse_transient_second_row(self):
        frame = raster(True)
        one = m.signature(frame)
        two = m.signature(raster(True, True))
        sparse_row = m.Row((240, 272), (1 << (8 * 32)) - 1, 8 * 32)
        noisy = m.Signature((one.rows[0], sparse_row), one.masks)
        before = m.Interval(0, 7, one, [(i, 1.0) for i in range(7)])
        after = m.Interval(11, 17, one, [(i, 1.0) for i in range(11, 17)])
        middle = m.Interval(7, 11, noisy, [(i, 1.0) for i in range(7, 11)])
        self.assertTrue(m._transient_row(before, middle, after))
        self.assertFalse(m._transient_row(
            before, m.Interval(7, 11, two, []), after))
        spool = BytesIO(frame.tobytes() * 17)
        refined = m._refine(spool, [before, middle, after], 17)
        self.assertEqual([(s.start, s.end) for s in refined], [(0, 17)])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "ffmpeg and ffprobe are not installed")
    def test_decode_30fps_mpeg_frames_one_for_one(self):
        bands = ([raster()] * 3 + [raster(True)] * 5
                 + [raster(True, True)] * 5 + [raster()] * 2)
        frames = []
        for band in bands:
            frame = Image.new("L", (m.WIDTH, m.HEIGHT), 35)
            frame.paste(band, (0, m.BAND_TOP))
            frames.append(frame.tobytes())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.pss"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "gray",
                 "-video_size", "512x448", "-framerate", "30", "-i", "pipe:0",
                 "-c:v", "mpeg2video", "-q:v", "2", "-bf", "2", "-f", "mpeg", str(path)],
                input=b"".join(frames), check=True)
            spool = BytesIO()
            spans, count = m._scan(path, spool)
        self.assertEqual(count, len(bands))
        self.assertEqual(len(spool.getvalue()), len(bands) * m.FRAME_BYTES)
        self.assertEqual([(s.start, s.end) for s in spans], [(3, 8), (8, 13)])


class Formats(unittest.TestCase):
    def test_ocr_preserves_line_breaks_and_averages_word_confidences(self):
        head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
        one = "5\t1\t1\t1\t1\t1\t10\t10\t30\t6\t91.2\tHello"
        two = "5\t1\t1\t1\t1\t2\t60\t10\t30\t6\t80.0\tthere!"
        three = "5\t1\t1\t1\t2\t1\t10\t20\t30\t6\t68.8\t|Again..."
        raw, conf = m._read_tsv("\n".join((head, one, two, three)))
        self.assertEqual((raw, conf), ("Hello there!\n|Again...", 80.0))
        self.assertEqual(m._clean(raw), "Hello there!\nAgain...")

    def test_pack_has_only_translated_entries_and_no_disc_text(self):
        entry = {"start": 60, "end": 66, "box": [121, 346, 392, 396],
                 "source": "Fixture", "ocr_raw": "Fixture", "confidence": 92}
        with tempfile.TemporaryDirectory() as tmp:
            source, out = (Path(tmp) / name for name in ("subs.json", "movies.json"))
            source.write_text(json.dumps(m._document({"EXAMPLE": [entry, entry]})))
            key = m.line_key("EXAMPLE", 1)
            m.write_pack(source, {key: b"#64ber\ndort"}, out, texts={key: "Über\ndort"})
            self.assertEqual(json.loads(out.read_text()), m._document({"EXAMPLE": [{
                "start": 60, "end": 66, "box": [121, 346, 392, 396],
                "data": b"#64ber\ndort".hex(), "text": "Über\ndort",
            }]}))
            m.write_pack(source, {key: b"#1bber\ndort"}, out)
            self.assertEqual(json.loads(out.read_text())["movies"]["EXAMPLE"][0]["text"],
                             "Über\ndort")
            with self.assertRaisesRegex(ValueError, "unknown translation keys"):
                m.write_pack(source, {"EXAMPLE:2": b"unknown"}, out)


if __name__ == "__main__":
    unittest.main()
