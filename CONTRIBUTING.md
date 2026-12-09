# Contributing

## No game data

**No data from the game** goes into this repository: no original text (not even quoted
lines), graphics, sound, program files, disc bytes, disc images, or anything from `work/`.
Everyone works with their own, legally obtained disc; `a2t` reads the original text from it
locally. Pull requests with game data are closed.

## How to work

- Guide: `AGENTS.md`. Tests use synthetic data only: `PYTHONPATH=. python3 tests/test_*.py`
  (GitHub Actions runs them on every push and pull request).
- New games come as plugins under `a2t/games/<game>/`; the core stays game-neutral.
- Small pull requests are easiest to review.
