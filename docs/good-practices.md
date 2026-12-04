# Good practices — RetroBridge

All user‑facing text in RetroBridge is **hard‑coded in English**. Technical identifiers that contain `roms` (e.g. `roms_subpath`, `roms_manager.db`, SD path `ROMs`) are kept for compatibility with front‑ends such as ES‑DE, Knulli and Batocera.

- Never commit personal configuration (`config.toml`, `rpc.env`, `.db`, `.torrent`).
- The repo is licensed MIT with a legal disclaimer; history is squashed to a single public‑release commit.
- Export UX matches the `status` visual grammar: plan/present/outdated/unmanaged/waiting tags, live progress bars, no truncation.
- Staging for DVD images lives on a real disk (`data_dir/staging`), never on `/tmp` (tmpfs). Use `[paths] staging_dir` to relocate if needed.
- Conversion errors are summarized (`ERROR`/`Fatal`) instead of dumping the full chdman/dolphin‑tool log.
- A `--no-warn` flag silences the "still downloading" notice.
- The `--quiet` / `--json` flags unchanged; progress bars are TTY‑only.
- Multi‑disc model: one `games` row + N `game_files`; disc family = text before `(Disc N)`; search uses title without region/language/per‑disc subtitles. `.m3u` is generated for every multi‑disc system (PSX, Saturn, Dreamcast, PS2, GameCube, Wii) from all discs present on the card, including discs from earlier exports.
- Platform‑specific alias handling: all MegaDrive aliases → `MEGADRIVE`; export only writes to the profile directory (`megadrive`), never to a second `genesis` tree. No false positives like `Neon Genesis`, `Operation Genesis`, PSP `Sega Genesis Collection`.
- Pin / unpinned games are **not** a feature any more (functions removed).
- “Start” / “Stop” commands in `tools` manage both Transmission and the sync timer via systemd.
- Export reports files present only on the SD card without deleting them; warns if games are still downloading; `--no-warn` silences that notice. Staging must never live inside a target: export refuses that configuration so its purge cannot delete card files.
