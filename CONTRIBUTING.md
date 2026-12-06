# Mitmachen / Contributing

## Keine Spieldaten / No game data

**Deutsch:** In dieses Repository kommen **keine Daten aus dem Spiel**: kein Originaltext
(auch keine zitierten Zeilen), keine Grafiken, kein Ton, keine Programmdateien, keine Bytes
von der Disc, keine Disc-Images und nichts aus `work/`. Jeder arbeitet mit seiner eigenen,
legal erworbenen Disc; `a2t` liest den Originaltext lokal daraus. Pull Requests mit
Spieldaten werden geschlossen.

**English:** **No data from the game** goes into this repository: no original text (not
even quoted lines), graphics, sound, program files, disc bytes, disc images, or anything
from `work/`. Everyone works with their own, legally obtained disc; `a2t` reads the
original text from it locally. Pull requests with game data are closed.

## Arbeitsweise / How to work

- Anleitung / guide: `AGENTS.md`; Tests mit synthetischen Daten / tests with synthetic data only: `PYTHONPATH=. python3 tests/test_*.py`
- Eine Datei pro Pull Request ist am leichtesten zu prüfen. /
  One file per pull request is easiest to review.
