"""Cover the movie source, batch and pack with synthetic data only."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from a2t import cli
from a2t.games.xenosaga import moviesubs, text
from a2t.project import Project


def caption(source, start, end, **extra):
    return {"source": source, "start": start, "end": end,
            "box": [100, 350, 412, 396], "proofread": True, **extra}


def make_font(a_width):
    font = text.Font(bytes(0x78240))
    for code, width in ((text.ASCII2EUC[ord("A") - 32], a_width),
                        (0xa3d8, 14), (text.escape_code(0x1f), 11)):
        slot = text.check_proportional(code >> 8, code & 0xff)
        font.metrics[slot] = (1, width - 2)
    return font


class MovieSource(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "a2t.json").write_text(json.dumps({
            "default_lang": "de", "languages": {"de": {"substitutions": {"ß": "ss"}}},
            "games": {"ep1": {"plugin": "xenosaga", "sources": ["movie"]}},
        }), encoding="utf-8")
        self.project = Project(self.root)
        self.plugin = self.project.plugin("ep1")
        self.plugin._fonts = {0: make_font(8), 1: make_font(12)}
        self.source = self.plugin.movie_source
        self.source.parent.mkdir(parents=True)
        self.entries = [
            caption("First", 1, 61),
            caption("Noise", 62, 65, false_positive=True),
            caption("Second\nrow", 70, 90, box_problem=True),
            caption("First", 100, 130, box=[120, 350, 392, 378]),
            caption("Last", 140, 180, split_problem=True),
        ]
        self.save_source(self.entries)

    def save_source(self, entries):
        doc = moviesubs._document({"1022": entries, "TEST": [caption("First", 1, 31)]})
        self.source.write_text(json.dumps(doc), encoding="utf-8")

    def extract(self):
        cat = self.plugin.extract(log=lambda _: None)
        self.project.save_catalog("ep1", cat)
        return cat["units"]

    def command(self, *args):
        with patch("a2t.cli._prj", return_value=self.project), redirect_stdout(StringIO()) as out:
            cli.main(args)
        return out.getvalue()

    def test_extract_merges_only_within_movie_and_preserves_indices(self):
        first, second, last, other = units = self.extract()
        self.assertEqual([u["source"] for u in units], ["First", "Second\nrow", "Last", "First"])
        self.assertEqual([u["bucket"] for u in units], ["mv1022"] * 3 + ["mvTEST"])
        self.assertTrue(all(u["id"].startswith("ep1-m") and u["speaker"] is None
                            and u["src"] == u["kind"] == u["box"] == "movie" for u in units))
        self.assertNotEqual(first["id"], other["id"])
        self.assertEqual(first["occurrences"], [
            {"movie": "1022", "index": i, **{k: self.entries[i][k] for k in ("start", "end", "box")}}
            for i in (0, 3)
        ])
        self.assertAlmostEqual(first["duration_seconds"], 1.001)
        self.assertEqual(second["source_lines"], 2)
        self.assertEqual([u["prev"] for u in units], [None, first["id"], second["id"], None])
        self.assertEqual([u["next"] for u in units], [second["id"], last["id"], None, None])
        # Reordering the source JSON changes the pack keys, but not the IDs or timeline.
        self.save_source(list(reversed(self.entries)))
        reordered = self.extract()
        self.assertEqual([u["id"] for u in units], [u["id"] for u in reordered])
        self.assertEqual([o["index"] for o in reordered[0]["occurrences"]], [4, 1])

    def test_missing_source_does_not_prevent_other_sources(self):
        self.source.unlink()
        self.plugin.cfg["sources"].insert(0, "evt")
        logs = []

        def fake_evt(files, log):
            self.plugin._add("evt", b"Fixture", ["TEST.evt", "class", 1],
                             kind="dialogue", box="cf", file="TEST.evt")

        with patch.object(self.plugin, "_extract_evt", side_effect=fake_evt):
            cat = self.plugin.extract(log=logs.append)
        self.assertEqual([u["src"] for u in cat["units"]], ["evt"])
        self.assertTrue(any("subs.json missing, skipping" in line for line in logs))

    def test_next_exposes_duration_and_context(self):
        self.extract()
        self.command("next", "--file", "mv1022", "--lang", "de", "--name", "fixture")
        batch = json.loads((self.project.work / "batches/de/mv1022-fixture.json").read_text())
        self.assertEqual(batch["boxes"]["movie"]["limit_px"], 480)
        self.assertEqual(batch["boxes"]["movie"]["lines_per_page"], 2)
        first, second, last = batch["items"]
        self.assertAlmostEqual(first["duration_seconds"], 1.001)
        self.assertEqual(second["context_before"][-1]["source"], first["source"])
        self.assertEqual(last["context_before"][-1]["source"], second["source"])

    def test_fit_uses_font1_movie_metrics_and_manual_rows(self):
        fit = self.plugin.fit("A" * 40 + "\nＸ", "movie", font=0)
        self.assertEqual(fit["lines"], [(480, "A" * 40), (14, "Ｘ")])
        self.assertEqual(fit["errors"], [])
        target = "A" * 21 + " " + "A" * 20
        overflow = self.plugin.fit(target, "movie")
        self.assertEqual(overflow["lines"], [(501, target)])
        self.assertRegex(overflow["errors"][0], "501 px, limit 480")
        self.assertEqual(self.plugin.fit(" ", "movie")["lines"], [])
        self.assertIn("3 lines, at most 2", self.plugin.fit("A\nA\nA", "movie")["errors"])
        self.assertTrue(self.plugin.fit("A\tA", "movie")["errors"])

    def test_check_reports_overlong_movie_rows_as_errors(self):
        first, *_ = self.extract()
        batch = self.project.work / "batch.json"
        batch.write_text(json.dumps({"lang": "de", "items": [
            {"id": first["id"], "target": "A" * 41},
        ]}), encoding="utf-8")
        with (patch("a2t.cli._prj", return_value=self.project),
              redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as failure):
            cli.main(["check", str(batch)])
        self.assertEqual(failure.exception.code, 1)
        self.assertIn("error: line 1 is 492 px, limit 480 px", out.getvalue())

    def test_pack_sends_all_translated_occurrences_and_omits_untranslated(self):
        first, *_ = self.extract()
        out = self.project.work / "packs/ep1-de"
        pack_args = ("pack", "--game", "ep1", "--lang", "de")
        self.command(*pack_args)
        self.assertFalse((out / "movies.json").exists())
        self.assertNotIn("movies", json.loads((out / "language.json").read_text()))
        target = "Maß\nA"
        data = b"Ma#1f\nA"
        keys = {"1022:0", "1022:3"}
        self.project.set_translations("de", [(first, {"text": target})])
        with (patch.dict(text.CHAR_ESCAPES, {"ß": 0x1f}),
              patch.dict(text.ESCAPE_CHARS, {0x1f: "ß"}),
              patch.object(moviesubs, "write_pack", wraps=moviesubs.write_pack) as write_pack):
            self.command(*pack_args)
            write_pack.assert_called_once_with(
                self.source, dict.fromkeys(keys, data), out.with_name("ep1-de.partial") / "movies.json",
                texts=dict.fromkeys(keys, target),
            )
        manifest = json.loads((out / "language.json").read_text())
        self.assertEqual(manifest["movies"], {"file": "movies.json", "count": 2})
        self.assertEqual(manifest["files"], [])
        doc = json.loads((out / "movies.json").read_text())
        self.assertEqual(doc["movies"], {"1022": [
            {**{k: self.entries[i][k] for k in ("start", "end", "box")},
             "data": data.hex(), "text": target}
            for i in (0, 3)
        ]})


if __name__ == "__main__":
    unittest.main()
