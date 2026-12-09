# agent2translate (a2t)

> **Keine Spieldaten.** Dieses Repository und seine Releases enthalten **keine Daten aus
> Xenosaga**: keinen Originaltext, keine Grafiken, keinen Ton, keine Programmdateien, keine
> Bytes von der Disc und keine Disc-Images. Alles, was vom Spiel stammt, liest `a2t` aus
> deiner **eigenen, legal erworbenen Disc**, und es bleibt auf deinem Rechner (`work/` ist
> gitignored). Beiträge, die Spieldaten enthalten, werden nicht angenommen.
>
> **No game data.** This repository and its releases contain **no Xenosaga data**: no
> original text, graphics, sound, program files, disc bytes or disc images. Everything that
> comes from the game is read from **your own, legally obtained disc** and stays on your
> machine. Contributions that contain game data are not accepted.

Ein Werkzeug, mit dem KI-Agenten (Codex, Claude) Spiele übersetzen und dabei für **jede
Zeile genau sehen, wie viel Platz das Spiel hat**: Pixelbreite pro Zeile mit den echten
Font-Metriken, automatischer Zeilenumbruch wie in der Engine, Zeilen pro Seite,
Puffergrößen, Speicherbudget pro Datei, Steuer-Tags und Glossar.

Allgemein gebaut (Spiele kommen als Plugins), erstes Projekt: **Xenosaga Episode I → Deutsch**.

## Aufbau

```
bin/a2t                 Kommando (Python 3, nur Standardbibliothek; Pillow optional für PNGs)
a2t/                    Kern: CLI, Projekt, Übersetzungsspeicher, Glossar, Checks
a2t/games/xenosaga/     Plugin: ISO + Archiv, FL00-Volumes, Java-Klassen, Font, Layout
AGENTS.md               Anleitung für Agenten (CLAUDE.md verweist darauf)
tests/                  Tests mit synthetischen Daten (PYTHONPATH=. python3 tests/test_*.py)
```

Die Projekte (Übersetzungen, Glossar, Styleguide) liegen in eigenen Repos, für Xenosaga
in **xenosaga-translations** neben diesem Ordner:

```
xenosaga-translations/
  a2t.json              Projekt: Spiele, Sprachen, Font-Patches
  a2t.local.json        nur lokal (gitignored): Pfade zu deinen Disc-Images
  glossary.json         gemeinsames Glossar für alle Episoden
  style/de.md           Styleguide Deutsch (Anrede, Typografie, offene Entscheidungen)
  research/             Story/Ton, Figurenstimmen, Terminologie (von Haiku-Agenten)
  translations/de/ep1/  die Übersetzungen, eine JSON-Datei pro Skriptdatei
  work/                 aus deiner Disc erzeugt (gitignored, nie teilen): Katalog, Batches
```

`a2t` findet ein Projekt über die `a2t.json` im aktuellen Ordner (oder `A2T_PROJECT`).

Die Übersetzungsdateien enthalten nur ID, deutschen Text und Status, keinen Originaltext.
Der englische Text kommt aus deinem ISO oder, für eingebrannte Filmuntertitel, aus
der lokalen `work/ep1/movies/subs.json` (`a2t extract`).

## Einrichten (einmal)

```bash
cd ../xenosaga-translations
../agent2translate/bin/a2t extract ep1        # liest das ISO, ~1,5 s
../agent2translate/bin/a2t status
```

Disc-Pfade stehen in `xenosaga-translations/a2t.local.json` (Vorlage: `a2t.local.example.json`) (Episode I), dazu der Pfad zum
Decomp (`decomp`) für die Programmtexte.

## Einen Übersetzungsauftrag an einen Agenten geben

Den Agenten (Codex, Claude Code, …) im Ordner `xenosaga-translations` starten und ihm
`AGENTS.md` zu lesen geben. Beispiel mit Codex:

```bash
codex exec --sandbox workspace-write "Lies ../agent2translate/AGENTS.md und style/de.md. Übersetze mit a2t die Datei ST0010 vollständig ins Deutsche (a2t next --lang de --file ST0010, dann check, dann apply --by codex). Melde am Ende offene Fragen und Glossar-Vorschläge." < /dev/null
```

Mehrere Agenten können parallel an **verschiedenen Dateien** arbeiten (`--file`), weil jede
Skriptdatei ihre eigene Übersetzungsdatei hat.

## Wichtige Befehle

| Befehl | Zweck |
|---|---|
| `a2t next --lang de --file ST0010` | Batch mit Quelltext, Kontext, Box-Limits, Glossartreffern |
| `a2t check <batch>` | Pixelbreiten, Umbruch, Zeilen, Tags, Glossar, Zeichen |
| `a2t apply <batch> --by codex` | übernimmt fehlerfreie Zeilen (Status `draft`) |
| `a2t fit "Text" --box cf` | wie viel Platz ist da? |
| `a2t find "Gnosis" --target` | wie wurde etwas bisher übersetzt? |
| `a2t status --files open` | Fortschritt, offene Dateien |
| `a2t next --review draft` / `a2t mark reviewed <ids>` | Korrekturdurchgang |
| `a2t glossary list --open` / `glossary set "Term" "Übersetzung" --status fixed` | Glossar |
| `a2t autofill --lang de` | Sprecher-Labels aus dem Glossar, Zeilen ohne Wörter |
| `a2t budget` | Dateigröße gegen Speicher-Slot (0x2D000 pro Szene) |
| `a2t build --game ep1 --iso Xenosaga1-DE.iso` | gepatchtes ISO (oder `--out DIR` für lose Dateien) |
| `a2t build --game ep1 --src <port-quellen>` | Programmtexte zusätzlich in die C-Quellen des Ports schreiben |
| `a2t next --lang de --file c_menu_shop` / `--file umn_mail_0002` | Batches für Programmtexte / U.M.N. |
| `a2t next --lang de --file mv1022` | Batch für eingebrannte Filmuntertitel eines Films |
| `a2t pack --lang de` | Sprachpaket zum Teilen, ohne Spieldaten (siehe unten) |
| `a2t pack-apply <paket> --compare` | Paket auf die eigene Disc anwenden und gegen `a2t build` prüfen |

## Sprachpakete

Ein Sprachpaket ist die Übersetzung als Daten, die man frei teilen darf: Es enthält
**keine Spieldaten**. Jeder Spieler baut die übersetzten Dateien selbst aus seiner
eigenen Disc. Eine neue Sprache braucht keinen Code, nur Übersetzungen, Glossar-Ziele
und einen Styleguide im Projekt, dann `a2t pack --lang <code>`.

```
work/packs/ep1-de/
  language.json   Spiel, Disc, Sprache, Autoren, Version; je Datei Größe und CRC32
                  von Original und Ergebnis
  strings.json    Programmtexte (Menüs, Items, Kampf) für Ports, die das Programm
                  kompilieren: Quelldatei + Symbol (oder Funktion) + Offset, Text, Bytes
  movies.json     übersetzte Filmuntertitel mit Zeit und Box für das Overlay im PC-Port
                  (nur wenn Filmuntertitel übersetzt wurden)
  files/…bps      ein BPS-Patch pro geänderter Archivdatei (Skripte, U.M.N., Datentabellen)
  ps2/…bps        Patches für SLUS und Overlays (für ein PS2-Image, z. B. PCSX2)
```

- Die Patches kopieren alles, was im Original schon steht, von der Disc des Spielers.
  Gespeichert sind nur die neuen Texte und die Bytes drumherum, die sich ändern mussten
  (Längen, Offsets). `a2t pack` prüft das bei jedem Patch und schreibt kein Paket, das
  einen Lauf von Originalbytes enthält.
- Selbst gezeichnete Zeichen (das ß) liegen zusätzlich unter `font/` für Ports, die Text
  selbst zeichnen. Zeichen, die aus einer anderen Disc kommen würden, stehen nur als
  Anweisung in `language.json` (`font_patches`), ohne Pixel.
- `a2t pack-apply` ist die Referenz für Launcher: Es prüft die CRCs der Disc-Dateien,
  wendet die Patches an und schreibt lose Dateien (`--out`) oder ein Image (`--iso`).
- Für die Disc-Prüfung reicht BPS selbst (CRC32 von Quelle, Ziel und Patch im Patch).

## Was Episode I abdeckt

Sechs Textquellen, jede Einheit trägt ihre Quelle (`src`) und ihr Fenster (`box`):

- **Skripte** (`evt`, 7.474 Einheiten): Feldgespräche,
  Zwischensequenz-Untertitel, Skriptmenüs, Sprecher-Labels. Debug-Strings und interne
  Bezeichner werden automatisch ausgefiltert.
  EUC-Steuerkreuz- und Tastensymbole bleiben als Unicode im Text und werden im Spiel als
  EUC geschrieben.
- **Programmtexte** (`cstr`, 2.266 Einheiten): Menüs, Hilfezeilen, Item-/Fähigkeits-/Äthernamen,
  Kampfmeldungen, Shop, Speichern/Laden, Kartenspiel, Casino. Gefunden über die C-Quellen
  des Decomps (`games.ep1.decomp` in `a2t.local.json`) und im SLUS/den Overlays der Disc
  lokalisiert (11 doppeldeutige Texte bleiben vorerst außen vor). Harte Grenze ist die feste Arraygröße (`max_bytes`, Umlaute kosten 3 Byte). Menü-Beschriftungen im Sprite-Tag-Font (94 Einheiten, Box `tag`, Liste in `a2t/games/xenosaga/tagfont.json`, im Decomp bis `PrintTagFont` verfolgt) können nur A–Z, a–z, 0–9 und `: / . -`.
  Gebaut wird in place ins ISO und mit `a2t build --src <Quellbaum>` in die C-Quellen des
  Ports (gleiche Arraygrößen, also gleiches Layout).
- **U.M.N.** (`umn`, 1.798 Einheiten): Mails und Datenbankseiten (Betreff, Absender,
  Titel, Absätze, ohne automatischen Umbruch), die Header-Listen werden automatisch
  nachgezogen, die Datenbankliste wird nach den übersetzten Titeln neu sortiert
  (`db_fileno.txt`, Buchstabenleiste A–Z wie im Original), die Manzai-Dialoge (`event00–18.txt`) und die Plug-in-Texte. Bilder in
  den Seiten werden beim Längerwerden verschoben.
- **Kampfskripte** (`think`, 420 Einheiten): sichtbare `MSG`-Befehle der Kampf-KI,
  darunter das Tutorial und Ansagen im Kampf. Die Meldungen nutzen font1, Zeilenumbrüche
  sowie `{1E..}` für Icons und `{1F}` für Seitenwechsel. Längere Texte werden per
  VM-Sprung ausgelagert, ohne vorhandene Code- und Tabellenadressen zu verschieben.
  Das Limit pro Skript ist `0x4000` Byte. Liegt die Karte in einem `scene\\cf*.a`-Archiv,
  lädt das Spiel die Kopie daraus. Der Build ändert deshalb auch die ungepackten
  Einträge der betroffenen Szenenarchive und führt deren Endoffset-Tabelle nach.
- **Datentabellen** (`dat`, 518 Einheiten): `evtitem.dat` (118, je zwei Zeichenketten
  in 128 Byte), `mapex.bin` (60, drei Blöcke mit festen Startoffsets),
  `CASINO.res` (66, feste Felder mit 40, 80 oder 28 Byte inklusive NUL) und
  `card.dat` (274, Namen und Kartentexte mit 32-Bit-Offsets in einen Textpool).
  Feste Bytebudgets prüft `a2t check`, gemeinsame Block- und Dateibudgets
  `a2t budget` und der Build. Karten verwenden eigene Escape-Zeichen auf der Disc,
  die im Katalog als normale Satzzeichen und Zeilenumbrüche erscheinen.
- **Eingebrannte Filmuntertitel** (`movie`): aus der lokalen, korrekturgelesenen
  `work/ep1/movies/subs.json`. Fehlt sie, überspringt `a2t extract ep1` diese
  Quelle. Gleicher Text im selben Film wird einmal übersetzt. Im Batch steht unter
  `duration_seconds` die kürzeste Einblenddauer aller Vorkommen. Der PC-Port
  zentriert die Zeilen mit `font1`, ohne sie automatisch umzubrechen. Höchstens
  zwei Zeilen à 480 px verwenden. Nach Änderungen an `subs.json` den Katalog vor
  dem Packen neu extrahieren, damit die Vorkommensindizes wieder stimmen.
  Diese Übersetzungen ändern keine Videodaten im PS2-Image.
- **ß:** selbst gezeichnet (`xenosaga-translations/glyphs/`, je eine Datei für die dünne und die
  kursive Schrift, als Text: 24 Zeilen à 20 Pixel in vier Grautönen), in die freie Zelle `#1F`.
  Eigene Pixel, darf ins Sprachpaket. Andere Sprachen bringen ihre fehlenden Zeichen genauso mit.
- **Deutsche Anführungszeichen „ “, ‚ ‘, …** sind im Original-Font vorhanden.
- **Noch nicht:** Grafiken mit Text (Titelbild, Menügrafiken, Kampf-HUD).
- **ISO-Patch:** Dateien, die wachsen, werden ans Image-Ende gehängt und das
  Archivverzeichnis umgebogen. Mit dem eigenen Leser (gleiche Logik wie Spiel und Launcher)
  geprüft; im Port und in PCSX2 noch nicht im Spiel getestet. SLUS und Overlays werden in
  place gepatcht (Größe bleibt gleich).
- `--strip-debug` beim Bauen leert reine Debug-Strings und schafft so Platz in knappen
  Skriptdateien (z. B. SCE03003D: 12,5 KB → 20,5 KB frei).

## Lizenz

agent2translate steht unter der **GNU General Public License v3.0 oder später**
(`GPL-3.0-or-later`, siehe `LICENSE`), wie die PC-Ports. Das gilt für das Werkzeug, nicht für
Spiele oder deren Daten: Xenosaga, sein Text und seine Marken gehören ihren Rechteinhabern,
und nichts davon ist in diesem Repository.
