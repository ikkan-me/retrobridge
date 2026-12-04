"""Read-only inspection of an export target (SD card).

`tools check` answers two questions: what is actually on the card, and does it
match the export history stored in the database. Deep verification is opt-in:
a full pass over a large card is I/O bound and can take hours.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from retrobridge.config import Config, load_config
from retrobridge.domain.systems import normalize_system
from retrobridge.domain.target import read_target_metadata
from retrobridge.profiles.loader import Profile, load_profile
from retrobridge.storage.db import get_db_connection, get_db_path

# Temporary files left behind by an interrupted copy or conversion.
LEFTOVER_SUFFIXES = (".new", ".part", ".tmp", ".crdownload")

# Metadata written by the frontend (ES-DE, Knulli) and media folders it may
# create. They are not game files and must not be reported as unrecorded.
FRONTEND_FILES = {"systeminfo.txt", "gamelist.xml"}
FRONTEND_DIRS = {"images", "videos", "media", "downloaded_images", "downloaded_videos"}

# One command per format we know how to verify. The path is appended last, so
# `chdman verify -i <file>` and `unzip -t <file>` both fit.
VERIFY_COMMANDS: Dict[str, tuple[str, List[str]]] = {
    ".chd": ("chdman", ["verify", "-i"]),
    ".rvz": ("dolphin-tool", ["verify", "-i"]),
    ".zip": ("unzip", ["-t"]),
}

Runner = Callable[[List[str]], tuple[int, str]]
Progress = Callable[[int, int, str], None]


class CheckError(Exception):
    """A configuration or target problem that prevents inspection."""


@dataclass
class CheckResult:
    target: str
    mount_path: str
    profile: str
    target_uuid: str
    db_available: bool
    verify: bool
    systems: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    missing: List[Dict[str, Any]] = field(default_factory=list)
    extra: List[Dict[str, Any]] = field(default_factory=list)
    size_mismatch: List[Dict[str, Any]] = field(default_factory=list)
    leftovers: List[Dict[str, Any]] = field(default_factory=list)
    m3u_missing: List[Dict[str, Any]] = field(default_factory=list)
    corrupt: List[Dict[str, Any]] = field(default_factory=list)
    skipped_verify: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (
            self.missing
            or self.size_mismatch
            or self.m3u_missing
            or self.corrupt
            or self.errors
        )

    @property
    def has_warnings(self) -> bool:
        return bool(self.extra or self.leftovers or self.warnings)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "mount_path": self.mount_path,
            "profile": self.profile,
            "target_uuid": self.target_uuid,
            "db_available": self.db_available,
            "verify": self.verify,
            "ok": self.ok,
            "has_warnings": self.has_warnings,
            "systems": self.systems,
            "missing": self.missing,
            "extra": self.extra,
            "size_mismatch": self.size_mismatch,
            "leftovers": self.leftovers,
            "m3u_missing": self.m3u_missing,
            "corrupt": self.corrupt,
            "skipped_verify": self.skipped_verify,
            "warnings": self.warnings,
            "errors": self.errors,
        }


def _pick_target(cfg: Config, target_name: Optional[str]):
    if target_name:
        if target_name not in cfg.targets:
            raise CheckError(
                f"Unknown target: '{target_name}'. "
                f"Available targets: {', '.join(sorted(cfg.targets)) or 'none'}"
            )
        return cfg.targets[target_name]
    if not cfg.targets:
        raise CheckError("No target is configured. Add one with `retrobridge setup`.")
    if len(cfg.targets) == 1:
        return next(iter(cfg.targets.values()))
    raise CheckError(
        "Several targets are configured "
        f"({', '.join(sorted(cfg.targets))}); use --target."
    )


def _relative_exported_path(
    exported_file: str, mount_path: Path, roms_subpath: str = "ROMs"
) -> Path:
    """Best-effort card-relative path for a file recorded by an export.

    `export_files.exported_file` stores the absolute path used at export time.
    If the card was mounted elsewhere, rebuild the path from its ROMs component
    so the comparison still works. The subpath differs between profiles
    (`ROMs` for ES-DE, `roms` for Knulli), hence the parameter.
    """
    path = Path(exported_file)
    try:
        return path.relative_to(mount_path)
    except ValueError:
        pass
    parts = path.parts
    lowered = [part.lower() for part in parts]
    if roms_subpath.lower() in lowered:
        index = lowered.index(roms_subpath.lower())
        return Path(roms_subpath, *parts[index + 1:])
    return Path(path.name)


def _leftover_reason(name: str, size: int) -> Optional[str]:
    if Path(name).suffix.lower() in LEFTOVER_SUFFIXES or name.endswith("~"):
        return "temporary file"
    if size == 0:
        return "empty file"
    return None


def _walk_system(root: Path, mount_path: Path) -> List[tuple[Path, int]]:
    found: List[tuple[Path, int]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name
            for name in dirnames
            if not name.startswith(".") and name.lower() not in FRONTEND_DIRS
        ]
        for name in filenames:
            if name.startswith(".") or name.lower() in FRONTEND_FILES:
                continue
            path = Path(dirpath) / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            found.append((path.relative_to(mount_path), size))
    return found


def _load_export_rows(
    target_uuid: str, db_path: Optional[str]
) -> tuple[List[Dict[str, Any]], bool]:
    """Export history for this card, or an empty list when unavailable."""
    if not target_uuid or not get_db_path(db_path).is_file():
        return [], False
    try:
        with get_db_connection(db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table';"
                )
            }
            if "export_files" not in tables:
                return [], False
            rows = conn.execute(
                """
                SELECT ef.exported_file, ef.file_size, ef.disc_number,
                       g.title, g.system
                FROM export_files ef
                JOIN games g ON g.id = ef.game_id
                WHERE ef.target_id = ?;
                """,
                (target_uuid,),
            ).fetchall()
    except sqlite3.Error:
        return [], False
    return [dict(row) for row in rows], True


def _default_runner(cmd: List[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _last_line(output: str) -> str:
    lines = [line.strip() for line in output.replace("\r", "\n").splitlines()]
    return next((line for line in reversed(lines) if line), "")


def _verify_file(
    path: Path,
    suffix: str,
    runner: Optional[Runner],
    skipped: Dict[str, int],
    warned_tools: set,
    warnings: List[str],
) -> tuple[bool, str]:
    """Run the verifier for this format.

    Returns ``(supported, detail)``. A missing tool is reported once and the
    file is counted as skipped rather than failed.
    """
    spec = VERIFY_COMMANDS.get(suffix)
    if spec is None:
        skipped[suffix or "no-extension"] = skipped.get(suffix or "no-extension", 0) + 1
        return False, ""

    tool, args = spec
    if runner is None and not shutil.which(tool):
        skipped[suffix] = skipped.get(suffix, 0) + 1
        if tool not in warned_tools:
            warned_tools.add(tool)
            warnings.append(f"{tool} is not installed: {suffix} files were not verified.")
        return True, ""

    cmd = [tool, *args, str(path)]
    rc, output = (runner or _default_runner)(cmd)
    if rc == 0:
        return True, ""
    return True, _last_line(output) or f"verification failed (exit {rc})"


def _check_playlists(
    playlists: List[tuple[Dict[str, Any], Path]],
) -> List[Dict[str, Any]]:
    problems: List[Dict[str, Any]] = []
    for entry, path in playlists:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        missing = []
        for line in content.splitlines():
            reference = line.strip()
            if not reference or reference.startswith("#"):
                continue
            target = Path(reference)
            if not target.is_absolute():
                target = path.parent / target
            if not target.is_file():
                missing.append(reference)
        if missing:
            problems.append(
                {"system": entry["system"], "m3u": entry["path"], "missing": missing}
            )
    return problems


def check_target(
    target_name: Optional[str] = None,
    system: Optional[str] = None,
    verify: bool = False,
    config: Optional[Config] = None,
    db_path: Optional[str] = None,
    runner: Optional[Runner] = None,
    progress: Optional[Progress] = None,
) -> CheckResult:
    """Inspect a target card without writing to it.

    ``runner`` lets tests replace the external verifiers. When it is provided,
    tool availability is not checked (the fake runner is authoritative).
    """
    cfg = config or load_config()
    target_cfg = _pick_target(cfg, target_name)
    mount_path = Path(target_cfg.mount_path)
    if not mount_path.is_dir():
        raise CheckError(
            f"The mount point of target '{target_cfg.name}' is not accessible: {mount_path}"
        )

    try:
        profile: Profile = load_profile(target_cfg.profile)
    except FileNotFoundError as exc:
        raise CheckError(
            f"Unknown profile '{target_cfg.profile}' for target '{target_cfg.name}'."
        ) from exc

    meta = read_target_metadata(mount_path) or {}
    target_uuid = str(meta.get("uuid") or target_cfg.uuid or "")

    wanted = normalize_system(system).lower() if system else None
    if wanted and wanted not in profile.systems:
        raise CheckError(
            f"Unknown system '{system}' for profile '{profile.name}'. "
            f"Available systems: {', '.join(sorted(profile.systems))}"
        )

    result = CheckResult(
        target=target_cfg.name,
        mount_path=str(mount_path),
        profile=profile.name,
        target_uuid=target_uuid,
        db_available=False,
        verify=verify,
    )

    selected = {
        key: prof for key, prof in profile.systems.items() if wanted in (None, key)
    }
    dir_to_system = {prof.dir: key for key, prof in profile.systems.items()}
    result.systems = {
        key: {
            "dir": prof.dir,
            "files": 0,
            "bytes": 0,
            "missing": 0,
            "extra": 0,
            "size_mismatch": 0,
            "corrupt": 0,
        }
        for key, prof in selected.items()
    }

    inventory: Dict[str, Dict[str, Any]] = {}
    playlists: List[tuple[Dict[str, Any], Path]] = []
    for key, prof in selected.items():
        root = mount_path / profile.roms_subpath / prof.dir
        if not root.is_dir():
            continue
        for rel, size in _walk_system(root, mount_path):
            entry = {"system": key, "path": str(rel), "size": size}
            inventory[str(rel)] = entry
            result.systems[key]["files"] += 1
            result.systems[key]["bytes"] += size
            if rel.suffix.lower() == ".m3u":
                playlists.append((entry, mount_path / rel))

    rows, db_available = _load_export_rows(target_uuid, db_path)
    result.db_available = db_available
    if not target_uuid:
        result.warnings.append(
            "No .retrobridge-target metadata on this card: only the inventory was checked."
        )
    elif not db_available:
        result.warnings.append(
            "No export history for this card: files on the card cannot be cross-checked."
        )
    elif not rows and inventory:
        result.warnings.append(
            "No export is recorded for this card: every file is reported as unrecorded."
        )

    expected: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        rel = _relative_exported_path(
            str(row["exported_file"]), mount_path, profile.roms_subpath
        )
        rel_system = (
            dir_to_system.get(rel.parts[1])
            if len(rel.parts) > 1 and rel.parts[0] == profile.roms_subpath
            else None
        )
        if wanted and rel_system != wanted:
            continue
        expected[str(rel)] = {
            "system": rel_system or normalize_system(str(row["system"])).lower(),
            "path": str(rel),
            "size": int(row["file_size"] or 0),
            "title": row["title"],
        }

    for rel, exp in expected.items():
        entry = inventory.get(rel)
        if entry is None:
            result.missing.append(
                {
                    "system": exp["system"],
                    "path": rel,
                    "size": exp["size"],
                    "title": exp["title"],
                }
            )
            if exp["system"] in result.systems:
                result.systems[exp["system"]]["missing"] += 1
            continue
        if exp["size"] > 0 and entry["size"] != exp["size"]:
            result.size_mismatch.append(
                {
                    "system": exp["system"],
                    "path": rel,
                    "expected": exp["size"],
                    "actual": entry["size"],
                }
            )
            if exp["system"] in result.systems:
                result.systems[exp["system"]]["size_mismatch"] += 1

    leftover_paths: set = set()
    for rel, entry in inventory.items():
        reason = _leftover_reason(Path(rel).name, entry["size"])
        if reason is None:
            continue
        leftover_paths.add(rel)
        result.leftovers.append(
            {
                "system": entry["system"],
                "path": rel,
                "size": entry["size"],
                "reason": reason,
            }
        )

    if db_available:
        for rel, entry in inventory.items():
            name = Path(rel).name
            if (
                rel in expected
                or rel in leftover_paths
                or name.startswith(".")
                or name.lower().endswith(".m3u")
            ):
                continue
            result.extra.append(
                {"system": entry["system"], "path": rel, "size": entry["size"]}
            )
            result.systems[entry["system"]]["extra"] += 1

    result.m3u_missing = _check_playlists(playlists)

    if verify:
        verifiable = [entry for entry in inventory.values() if entry["path"]]
        total = len(verifiable)
        warned_tools: set = set()
        for index, entry in enumerate(verifiable, 1):
            if progress is not None:
                try:
                    progress(index, total, entry["path"])
                except Exception:
                    # A broken reporter must never break the inspection.
                    pass
            path = mount_path / entry["path"]
            supported, detail = _verify_file(
                path,
                Path(entry["path"]).suffix.lower(),
                runner,
                result.skipped_verify,
                warned_tools,
                result.warnings,
            )
            if supported and detail:
                result.corrupt.append(
                    {
                        "system": entry["system"],
                        "path": entry["path"],
                        "error": detail,
                    }
                )
                result.systems[entry["system"]]["corrupt"] += 1

    return result
