# Changelog

All notable changes to RetroBridge are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `retrobridge tools check [--target sd] [--system X] [--verify] [--json]`:
  read-only inspection of an export target. It compares the card with the
  export history, flags missing, unrecorded or size-mismatched files, leftover
  copies and broken `.m3u` playlists, and can deep-verify `.chd` / `.rvz` /
  `.zip` files with `chdman`, `dolphin-tool` and `unzip`.

### Fixed

- Export now builds `.m3u` playlists from every disc already present on the
  card, not only the discs copied by the current run. Incremental exports no
  longer leave a missing or incomplete playlist behind.
- `.m3u` generation is now enabled for GameCube, PS2 and Wii, whose multi-disc
  games were silently skipped because only PSX/Saturn/Dreamcast had the flag.
- Export refuses a staging directory located inside the target, so the staging
  purge can never delete files from the SD card.
- Export now reports a clear error when `chdman` or `dolphin-tool` is missing
  instead of copying an archive under a `.chd` / `.rvz` name (a file that looked
  exported but was unusable on the card).
- Export tests no longer depend on converters installed on the host, and the CI
  workflow uses the current `actions/checkout` and `actions/setup-python`.
- `tools start` / `tools stop` detect the real Transmission user unit
  (`transmission-daemon.service` on Debian/Ubuntu, `transmission.service`
  elsewhere) instead of assuming one name. `tools stop` now stops Transmission
  without disabling it at boot, and queues the stop with `--no-block` so a slow
  torrent flush no longer times out the CLI.
- System directories are canonicalised (`genesis` → `megadrive`), and a
  regression test guarantees a Mega Drive game is only written to the
  profile's `megadrive` directory.

## [2.0.0] — 2026-11-22

### Added

- Replayable `setup` wizard: paths, Transmission, scoring, SD destination, and timer.
- Multi-disc model (`game_files`) with automatic `.m3u` playlist generation.
- Incremental export to ES-DE and Knulli, with CHD/RVZ conversion and local staging.
- Incremental torrent scan via `torrent_meta`.
- `status` shows acquired size and in-progress download size.
- `tools verify` without an argument targets errored or corrupt torrents.
- `tools bios` points to RetroBios without duplicating its catalog.
- Export reports files present only on the SD card, without deleting them.
- Export reports every game: an **Export Plan** panel (planned / present /
  unmanaged / waiting) with full, untruncated `status`-style tables, then a
  live progress bar (overall games + current operation with byte progress
  for copies).
- Export reconciles the card by expected name + size, so a card filled by an
  earlier tool is not re-converted from scratch.
- New `--no-warn` flag silences the "still downloading" notice.
- `[paths] staging_dir` moves extraction/conversion staging (defaults to
  `data_dir/staging`).
- First stable release: pack import, scored selection, hard links, SD export.

### Fixed

- DVD-sized images (PS2) no longer fail with `Disk quota exceeded`: staging
  used `/tmp` (a RAM-backed tmpfs) and could not hold an unpacked DVD plus its
  `.chd`. Staging now lives on a real disk (`data_dir/staging`) and reports an
  actionable error when it is too small.
- A partial `.chd`/`.rvz` left behind by a failed or killed conversion is
  removed, and leftovers in staging are purged at the start of the next export.
- Conversion errors now show the actual cause instead of the whole `chdman`
  progress log.
- Card metadata (`systeminfo.txt`, `gamelist.xml`, images…) is no longer
  reported as unmanaged files.
- Export prints a clean message instead of a traceback when another
  RetroBridge command (timer) holds the lock.
- Multi-disc games whose disc names carry a per-disc subtitle
  (`(Disc 1) (Subsistence)`, `(Disc 2) (Persistence)`) now select every disc
  and generate the matching `.m3u` playlist.
- `find` recognizes a game that is already present even when the query
  includes a disc suffix (`... Disk 2`).
- `genesis` and `megadrive` are treated as one console everywhere
  (`list`, `find`, `pin`, `unpin`, `remove`), and legacy pack paths are no
  longer mistaken for Mega Drive (`.../Sony - PlayStation Portable/Sega
  Genesis Collection.zip`, `Neon Genesis`, `Operation Genesis`).
- Export of disc images: the whole disc set is extracted before conversion
  (`cue` + all `bin` tracks, `gdi` + tracks), so PSX/Saturn/CD games are
  converted instead of failing on a missing track.
- Export errors and file paths containing `[...]` no longer crash the CLI
  (they were parsed as Rich markup) and no longer leave staging files behind.
- Disc conversion has a timeout: a corrupt image can make `chdman` loop
  forever, which used to hang the export indefinitely.
