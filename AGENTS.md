# agent2translate – instructions for AI agents (Codex, Claude, ...)

## Rule number one: no game data

Never commit, push, paste into an issue or pull request, or attach to a release
anything that comes from the game: original text (not even quoted lines),
graphics, sound, program files, disc bytes, disc images, or anything from a
project's `work/` folder (it is generated from the user's disc and gitignored).
Translations hold only ID, translated text, status and a short hash of the
original. Language packs are made with `a2t pack`, which refuses patches that
carry original bytes. When in doubt, leave it out and ask the user.

agent2translate (`a2t`) lets agents translate game text and see, for every line, how
much room the game has for it. It reads the text straight from the user's disc image,
keeps translations in small JSON files, checks them against the game's real layout
rules (font metrics, box widths, line counts, buffer sizes, tags, glossary), and builds
patched game files or a patched disc image.

The command is `bin/a2t` (Python 3, stdlib only). Run it from inside a project folder
(the folder with `a2t.json`; projects live in their own repos, for Xenosaga
`xenosaga-translations` next to this one), or set `A2T_PROJECT`.

## Your job when you are given a translation task

1. Read the style guide of the target language first: `style/<lang>.md` in the project
   (for Xenosaga German: `xenosaga-translations/style/de.md`). Skim the glossary:
   `a2t glossary list`. Character voices and story: `research/*.md` in the project.
2. Get a batch: `a2t next --lang de --file ST0010` (one script file at a time keeps the
   dialogue in order; `--count N` limits the size, default 40). It prints the path of a
   JSON batch file in `work/batches/<lang>/`.
3. Fill every item's `"target"`. Each item has `source`, `speaker`, `context_before`
   (the preceding lines, with their translations if they exist), `box` (which window,
   see `"boxes"` at the top of the batch: pixel limit and lines per page),
   `source_lines` (lines the original takes) and `glossary` (terms in this line and
   their required translation). Optional `"note"` for questions or doubts.
4. `a2t check <batch>`: for each line it prints the wrapped lines with their pixel width
   and free pixels, plus errors and warnings. Fix all **errors**. Treat warnings
   seriously: more lines than the original, glossary deviations, identical-to-source.
5. `a2t apply <batch> --by codex` stores the lines (status `draft`). Lines with errors
   are refused.
6. Repeat with the next file (`a2t status --files open` lists files with open lines).

Useful while translating:
- `a2t fit "Ein Satz zum Testen" --box cf --lang de`: width and wrapping of any text.
- `a2t find "Gnosis" --target`: how a term was translated so far (consistency!).
- `a2t show <id>`: one line with context and its layout.
- `a2t set <id> "Text" --lang de`: store a single line (checked first).
- `a2t glossary show <term>`, `a2t glossary check`.

## Rules

- Never edit the files under `translations/` or `glossary.json` by hand-written scripts
  that bypass `a2t`; use `apply`, `set`, `glossary set`. Batches you may edit freely.
- Keep every `/[tag(...)]` exactly as in the source (only the name in `/[label(...)]`
  follows the glossary). Keep leading/trailing spaces and line breaks like the source.
- Write real characters (ä ö ü ß „ “ …), never `#xx` codes. If `check` says a character
  cannot be drawn, rephrase.
- Do not change the glossary's `fixed` decisions. Propose new terms or changes with
  `a2t glossary set "<term>" "<proposal>" --status proposed --note "..."` and mention
  them in your final report. Decisions (`--status fixed`) belong to the user.
- Do not run `a2t build --iso` or `a2t pack` unless the task asks for it.
- `work/` is generated from the user's own disc (game text): never copy it into git,
  issues, web services or reports beyond short quotes.

## Layout model (Xenosaga Episode I), so the numbers make sense

Every unit has a `box` (which window) and comes from one source (`src`). The batch lists
the boxes it uses with their limits.

Scripts (`src` evt, buckets like `ST0010`, `SCE01001`):
- `cf`: field talk window, text area 436 px, wraps automatically at spaces, 3 lines visible,
  then the player presses a button to scroll.
- `scene`: cutscene subtitles, 480 px per line, centred, max 3 lines per page, line breaks
  by hand (`\n`), voiced: keep it close to the original length.
- `menu`: one menu item per line; `query`: question above a menu; `label`: speaker name.

Program texts (`src` cstr, buckets `c_<C file>` like `c_menu_shop`): menus, help lines,
item/skill/ether names, battle messages, shop, save/load, card game, casino.
- The hard limit is `max_bytes`: the fixed size of the text's array in the program
  (SLUS/overlay). Umlauts and ß are escapes and take **3 bytes** each. `check` reports
  overruns as errors.
- `ui` / `name`: the pixel limit is a guide (original width + 25 %), because every menu
  has its own window. Keep it close to the original.
- `battle_name`: unit names in battle, 10 px fixed-width bitmap font, at most 16
  characters, no umlauts (write ae, oe, ue, ss).
- Keep `{..}` control code blocks (colours, style, positions) and `%d`/`%s` placeholders
  exactly, in order.

U.M.N. (`src` umn, buckets `umn_mail_0002`, `umn_db_9000`, `umn_event04`, `umn_plugins`):
- `uml_subject` / `uml_sender` (mail list, max 54/55 bytes), `uml_title` (database page).
- `uml_body`: one paragraph of a mail or database page. **No automatic wrapping**: break
  lines by hand, each line must fit 474 px. Mail bodies use fixed 10-px boxes (47 per
  line), so ASCII frames must keep their column count.
- `event`: the comic dialogues of Shion and the procurator (480 px, wraps at spaces);
  `{1F}` ends a page, at most 3 lines per page.
- `plugin_name` / `plugin_desc`: Plug-in screen (31 / 95 bytes).

Widths come from the game's own proportional font metrics (font1.tex), wrapping follows
the engine's `MSG_queuePop` (decomp `src/main/msg_init.c`). A line buffer holds 191
bytes (2 per glyph), a script file must fit its memory slot (`a2t budget`).

## Code map (for agents changing the tool itself)

- `a2t/cli.py`: commands. `a2t/project.py`: config, catalogs, translation store, glossary.
  `a2t/checks.py`: per-line checks. `a2t/pack.py`: language packs (`a2t pack`,
  `a2t pack-apply`), `a2t/bps.py`: BPS patches that never store bytes of the original.
- `a2t/games/<plugin>/plugin.py`: one plugin per game engine (`extract`, `fit`, `encode`,
  `build`, `build_sources`, `write_iso`). Xenosaga: `disc.py` (ISO + archive directory,
  also Episode II's), `pdb.py` (FL00 volumes), `javaclass.py` (constant pool rewrite,
  bytecode scan for string uses), `text.py` (encoding incl. control codes, metrics, line
  breaking), `fontimg.py` / `fontpatch.py` (font decoder/encoder, ß transplant),
  `cstr.py` (C string literals of the decomp, located in SLUS/overlays), `umn.py`
  (U.M.N. pages, header lists, event texts, Plug-in texts).
- Format references: the decompilation's `documentation/` (xsg-i-decomp), especially
  `formats/text-and-fonts.md`, `formats/scripts-and-archives.md`,
  `architecture/files-and-resources.md`.
