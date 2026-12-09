# agent2translate (a2t)

> **No game data.** This repository and its releases contain **no Xenosaga data**: no
> original text, graphics, sound, program files, disc bytes or disc images. Everything that
> comes from the game is read by `a2t` from **your own, legally obtained disc**, and it stays
> on your machine (`work/` is gitignored). Contributions that contain game data are not
> accepted.

A tool that lets AI agents (Codex, Claude, ...) translate games while seeing **exactly how
much room the game has for every line**: the pixel width of each line with the real font
metrics, automatic line wrapping as the engine does it, lines per page, buffer sizes, the
memory budget of each file, control tags and the glossary.

Built to be general (games come as plugins). First project: **Xenosaga Episode I → German**.

## Layout

```
bin/a2t                 the command (Python 3, standard library only; Pillow optional, for PNGs)
a2t/                    core: CLI, project, translation memory, glossary, checks, language packs
a2t/games/xenosaga/     plugin: ISO + archive, FL00 volumes, Java classes, font, layout
AGENTS.md               guide for agents (CLAUDE.md points to it)
tests/                  tests with synthetic data only (PYTHONPATH=. python3 tests/test_*.py)
```

Projects (translations, glossary, style guide) live in their own repositories. For Xenosaga
that is [xenosaga-translations](https://github.com/Piktrip/xenosaga-translations), cloned
next to this folder:

```
xenosaga-translations/
  a2t.json              project: games, languages, font patches
  a2t.local.json        local only (gitignored): paths to your disc images
  glossary.json         shared glossary for all episodes
  style/de.md           German style guide (forms of address, typography, open decisions)
  research/             story and tone, character voices, terminology
  translations/de/ep1/  the translations, one JSON file per script file
  work/                 made from your disc (gitignored, never share): catalog, batches, packs
```

`a2t` finds a project by the `a2t.json` in the current folder (or `A2T_PROJECT`).

The translation files hold only an ID, the translated text and a status, never the original
text. The English text comes from your disc image or, for burned-in movie subtitles, from the
local `work/ep1/movies/subs.json` (`a2t extract`).

## Setup (once)

```bash
git clone https://github.com/Piktrip/agent2translate
git clone https://github.com/Piktrip/xenosaga-translations
cd xenosaga-translations
cp a2t.local.example.json a2t.local.json      # enter the path to your disc image
../agent2translate/bin/a2t extract ep1        # reads the disc image, ~1.5 s
../agent2translate/bin/a2t status
```

Disc paths go into `xenosaga-translations/a2t.local.json` (template:
`a2t.local.example.json`), together with the path to the decomp (`decomp`) for the program
texts.

## Giving a translation job to an agent

Start the agent (Codex, Claude Code, ...) in the `xenosaga-translations` folder and have it
read `AGENTS.md`. Example with Codex:

```bash
codex exec --sandbox workspace-write "Read ../agent2translate/AGENTS.md and style/de.md. Use a2t to translate the file ST0010 completely into German (a2t next --lang de --file ST0010, then check, then apply --by codex). At the end, report open questions and glossary suggestions." < /dev/null
```

Several agents can work in parallel on **different files** (`--file`), because every script
file has its own translation file.

## Main commands

| Command | Purpose |
|---|---|
| `a2t next --lang de --file ST0010` | batch with source text, context, box limits, glossary hits |
| `a2t check <batch>` | pixel widths, wrapping, line counts, tags, glossary, characters |
| `a2t apply <batch> --by codex` | stores the lines without errors (status `draft`) |
| `a2t fit "Text" --box cf` | how much room is there? |
| `a2t find "Gnosis" --target` | how has something been translated so far? |
| `a2t status --files open` | progress, open files |
| `a2t next --review draft` / `a2t mark reviewed <ids>` | proofreading pass |
| `a2t glossary list --open` / `glossary set "Term" "Translation" --status fixed` | glossary |
| `a2t autofill --lang de` | speaker labels from the glossary, lines without words |
| `a2t budget` | file sizes against the memory slot (0x2D000 per scene) |
| `a2t build --game ep1 --iso Xenosaga1-DE.iso` | patched disc image (or `--out DIR` for loose files) |
| `a2t build --game ep1 --src <port-source>` | also write the program texts into the port's C sources |
| `a2t next --lang de --file c_menu_shop` / `--file umn_mail_0002` | batches for program texts / U.M.N. |
| `a2t next --lang de --file mv1022` | batch for the burned-in subtitles of one movie |
| `a2t pack --lang de` | language pack to share, without game data (see below) |
| `a2t pack-apply <pack> --compare` | apply a pack to your own disc and compare it with `a2t build` |

## Language packs

A language pack is the translation as data that may be shared freely: it contains **no game
data**. Every player builds the translated files from their own disc. A new language needs
no code, only translations, glossary targets and a style guide in the project, then
`a2t pack --lang <code>`.

```
work/packs/ep1-de/
  language.json   game, disc, language, authors, version; size and CRC32 of the original
                  and the result for every file
  strings.json    program texts (menus, items, battle) for ports that compile the program:
                  source file + symbol (or function) + offset, text, bytes
  movies.json     translated movie subtitles with timing and box, for the PC port's overlay
                  (only when movie subtitles were translated)
  files/…bps      one BPS patch per changed archive file (scripts, U.M.N., data tables)
  ps2/…bps        patches for SLUS and the overlays (for a PS2 image, e.g. for PCSX2)
```

- The patches copy everything that is already in the original from the player's disc. They
  store only the new text and the bytes around it that had to change (lengths, offsets).
  `a2t pack` checks this for every patch and writes no pack that carries a run of original
  bytes.
- Glyphs the project drew itself (the German ß) are also stored under `font/`, for ports
  that draw text themselves. Glyphs that would come from another disc appear only as an
  instruction in `language.json` (`font_patches`), without pixels.
- `a2t pack-apply` is the reference for launchers: it checks the CRCs of the disc files,
  applies the patches and writes loose files (`--out`) or an image (`--iso`).
- Every pack carries the no-game-data notice in `language.json` and `README.txt`. A project can
  add its own text to `README.txt` per language (`languages.<lang>.readme` in `a2t.json`,
  a string or a list of lines), e.g. the same notice in the pack's language.
- BPS itself is enough to verify the disc (the patch carries the CRC32 of source, target and
  patch).

## What Episode I covers

Six text sources; every unit carries its source (`src`) and its window (`box`):

- **Scripts** (`evt`, 7,474 units): field dialogue, cutscene subtitles, script menus,
  speaker labels. Debug strings and internal identifiers are filtered out automatically.
  D-pad and button symbols (EUC) stay in the text as Unicode and are written back as EUC.
- **Program texts** (`cstr`, 2,266 units): menus, help lines, item, skill and ether names,
  battle messages, shop, save/load, card game, casino. Found through the decomp's C sources
  (`games.ep1.decomp` in `a2t.local.json`) and located in the SLUS and the overlays on the
  disc (11 ambiguous texts are left out for now). The hard limit is the fixed array size
  (`max_bytes`; umlauts take 3 bytes). Menu labels in the sprite tag font (94 units, box
  `tag`, listed in `a2t/games/xenosaga/tagfont.json`, traced in the decomp down to
  `PrintTagFont`) can only show A–Z, a–z, 0–9 and `: / . -`.
  They are built in place into the disc image, and with `a2t build --src <source tree>` into
  the port's C sources (same array sizes, so the same layout).
- **U.M.N.** (`umn`, 1,798 units): mails and database pages (subject, sender, title,
  paragraphs, no automatic wrapping). The header lists are updated automatically, the
  database list is re-sorted by the translated titles (`db_fileno.txt`, with the A–Z letter
  bar as in the original), plus the manzai dialogues (`event00–18.txt`) and the plug-in
  texts. Pictures in the pages move down when the text gets longer.
- **Battle scripts** (`think`, 420 units): the visible `MSG` commands of the battle AI,
  including the tutorial and announcements in battle. The messages use font1, line breaks,
  `{1E..}` for icons and `{1F}` for page breaks. Longer texts are moved out with a VM jump,
  without shifting existing code or table addresses. The limit is `0x4000` bytes per script.
  When the map lies in a `scene\\cf*.a` archive, the game loads the copy from there, so the
  build also changes the unpacked entries of those scene archives and updates their end
  offset table.
- **Data tables** (`dat`, 518 units): `evtitem.dat` (118, two strings each in 128 bytes),
  `mapex.bin` (60, three blocks with fixed start offsets), `CASINO.res` (66, fixed fields of
  40, 80 or 28 bytes including NUL) and `card.dat` (274, names and card texts with 32-bit
  offsets into a text pool). `a2t check` checks fixed byte budgets, `a2t budget` and the
  build check shared block and file budgets. Cards use their own escape characters on the
  disc; in the catalog they appear as ordinary punctuation and line breaks.
- **Burned-in movie subtitles** (`movie`): from the local, proofread
  `work/ep1/movies/subs.json`. Without it, `a2t extract ep1` skips this source. The same text
  in the same movie is translated once. `duration_seconds` in the batch is the shortest
  display time of all occurrences. The PC port centers the lines in `font1` and does not wrap
  them: use at most two lines of 480 px. After changing `subs.json`, extract the catalog
  again before packing so that the occurrence indices match. These translations do not
  change any video data in the PS2 image.
- **ß:** drawn by the project (`xenosaga-translations/glyphs/`, one file each for the thin and
  the italic font, as text: 24 rows of 20 pixels in four grey levels), placed into the free
  cell `#1F`. Our own pixels, so it may go into the language pack. Other languages bring
  their missing characters the same way.
- **German quotation marks „ “, ‚ ‘, …** are in the original font.
- **Not yet:** graphics with text (title screen, menu graphics, battle HUD).
- **Disc image patch:** files that grow are appended to the end of the image and the archive
  directory is pointed to them. Checked with our own reader (the same logic as the game and
  the launcher); not yet tested in game in the port or in PCSX2. SLUS and the overlays are
  patched in place (their size stays the same).
- `--strip-debug` empties pure debug strings when building and so frees room in tight script
  files (e.g. SCE03003D: 12.5 KB → 20.5 KB free).

## License

agent2translate is licensed under the **GNU General Public License v3.0 or later**
(`GPL-3.0-or-later`, see `LICENSE`), like the PC ports. This covers the tool, not games or
their data: Xenosaga, its text and its trademarks belong to their owners, and none of it is
in this repository.
