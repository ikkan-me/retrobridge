"""Tests for `tools check`: read-only card inventory and integrity report."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from retrobridge.cli.user import app
from retrobridge.config import Config, TargetConfig
from retrobridge.services import check as check_module
from retrobridge.services.check import CheckError, check_target
from retrobridge.storage.db import get_db_connection, init_db

runner = CliRunner()


def _fixture(tmp_path: Path):
    mount = tmp_path / "sd"
    ps2 = mount / "ROMs" / "ps2"
    ps2.mkdir(parents=True)

    game = ps2 / "Ace Combat 04 - Shattered Skies (USA).chd"
    game.write_bytes(b"CHD" * 100)
    disc1 = ps2 / "Game (Disc 1).chd"
    disc1.write_bytes(b"DISC1" * 50)
    disc2 = ps2 / "Game (Disc 2).chd"
    disc2.write_bytes(b"DISC2" * 50)
    (ps2 / "Game.m3u").write_text(
        "Game (Disc 1).chd\nGame (Disc 2).chd\n", encoding="utf-8"
    )
    # Frontend metadata and media must not be reported as game files.
    (ps2 / "systeminfo.txt").write_text("frontend metadata", encoding="utf-8")
    (ps2 / "images").mkdir()
    (ps2 / "images" / "cover.png").write_bytes(b"png")
    (mount / ".retrobridge-target").write_text(
        json.dumps({"uuid": "card-uuid", "name": "sd", "profile": "esde"}),
        encoding="utf-8",
    )

    db_path = tmp_path / "check.db"
    init_db(str(db_path))
    with get_db_connection(str(db_path)) as conn:
        for title, exported in (
            ("Ace Combat 04", game),
            ("Game (Disc 1)", disc1),
            ("Game (Disc 2)", disc2),
        ):
            conn.execute(
                "INSERT INTO games (title, system, state, matched_torrent_id, "
                "matched_file_index, matched_file_path, matched_file_name) "
                "VALUES (?, 'ps2', 'linked', 1, 0, 'pack/file.zip', 'pack/file.zip');",
                (title,),
            )
            game_id = conn.execute(
                "SELECT id FROM games ORDER BY id DESC LIMIT 1;"
            ).fetchone()["id"]
            conn.execute(
                "INSERT INTO export_files (target_id, game_id, disc_number, "
                "source_file, exported_file, file_size) VALUES (?, ?, 1, ?, ?, ?);",
                ("card-uuid", game_id, "source", str(exported), exported.stat().st_size),
            )
        conn.commit()

    cfg = Config(
        targets={
            "sd": TargetConfig(
                name="sd", profile="esde", mount_path=mount, uuid="card-uuid"
            )
        }
    )
    return cfg, str(db_path), mount, ps2


def test_check_clean_card(tmp_path: Path):
    cfg, db_path, mount, _ = _fixture(tmp_path)

    result = check_target(config=cfg, db_path=db_path)

    assert result.ok
    assert not result.has_warnings
    assert result.db_available
    assert result.systems["ps2"]["files"] == 4
    assert result.systems["ps2"]["missing"] == 0
    assert result.systems["ps2"]["extra"] == 0
    assert not any("systeminfo" in item["path"] for item in result.extra)
    assert not any("images/" in item["path"] for item in result.extra)


def test_check_reports_missing_extra_and_size_mismatch(tmp_path: Path):
    cfg, db_path, mount, ps2 = _fixture(tmp_path)
    (ps2 / "Ace Combat 04 - Shattered Skies (USA).chd").unlink()
    (ps2 / "Unregistered.chd").write_bytes(b"x" * 10)
    (ps2 / "Game (Disc 1).chd").write_bytes(b"short")

    result = check_target(config=cfg, db_path=db_path)

    assert not result.ok
    assert any(item["path"].endswith("Ace Combat 04 - Shattered Skies (USA).chd") for item in result.missing)
    assert any(item["path"].endswith("Unregistered.chd") for item in result.extra)
    assert any(item["path"].endswith("Game (Disc 1).chd") for item in result.size_mismatch)
    assert result.systems["ps2"]["missing"] == 1
    assert result.systems["ps2"]["extra"] == 1
    assert result.systems["ps2"]["size_mismatch"] == 1


def test_check_reports_leftovers_and_broken_playlists(tmp_path: Path):
    cfg, db_path, mount, ps2 = _fixture(tmp_path)
    (ps2 / "Game (Disc 2).chd").unlink()
    (ps2 / "copy.part").write_bytes(b"partial")
    (ps2 / "empty.chd").write_bytes(b"")

    result = check_target(config=cfg, db_path=db_path)

    reasons = {item["reason"] for item in result.leftovers}
    assert "temporary file" in reasons
    assert "empty file" in reasons
    assert result.m3u_missing
    assert "Game (Disc 2).chd" in result.m3u_missing[0]["missing"]
    assert not result.ok


def test_check_verify_marks_corrupt_files(tmp_path: Path):
    cfg, db_path, mount, _ = _fixture(tmp_path)
    seen: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> tuple[int, str]:
        seen.append(cmd)
        if cmd[0] == "chdman":
            return 1, "Verifying, 41.5% complete...\rDecompression error"
        return 0, "OK"

    result = check_target(config=cfg, db_path=db_path, verify=True, runner=fake_runner)

    assert seen and seen[0][:2] == ["chdman", "verify"]
    assert len(result.corrupt) == 3
    assert all("Decompression error" == item["error"] for item in result.corrupt)
    assert result.systems["ps2"]["corrupt"] == 3
    assert not result.ok


def test_check_verify_skips_missing_tool(tmp_path: Path, monkeypatch):
    cfg, db_path, mount, _ = _fixture(tmp_path)
    monkeypatch.setattr(check_module.shutil, "which", lambda tool: None)

    result = check_target(config=cfg, db_path=db_path, verify=True)

    assert result.ok
    assert result.skipped_verify.get(".chd") == 3
    assert any("chdman is not installed" in warning for warning in result.warnings)


def test_relative_exported_path_handles_profile_subpath():
    from retrobridge.services.check import _relative_exported_path

    mount = Path("/run/media/simtris/CARD")
    assert _relative_exported_path(
        "/run/media/simtris/CARD/roms/ps2/Game.chd", mount, "roms"
    ) == Path("roms/ps2/Game.chd")
    # Stale mount point: rebuild from the ROMs component with the profile case.
    assert _relative_exported_path(
        "/media/old/card/ROMs/ps2/Game.chd", mount, "roms"
    ) == Path("roms/ps2/Game.chd")


def test_check_knulli_lowercase_roms(tmp_path: Path):
    mount = tmp_path / "card"
    ps2 = mount / "roms" / "ps2"
    ps2.mkdir(parents=True)
    game = ps2 / "Game.chd"
    game.write_bytes(b"CHD" * 10)
    (mount / ".retrobridge-target").write_text(
        json.dumps({"uuid": "knulli-uuid", "name": "card", "profile": "knulli"}),
        encoding="utf-8",
    )
    db_path = tmp_path / "knulli.db"
    init_db(str(db_path))
    with get_db_connection(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO games (title, system, state, matched_torrent_id, "
            "matched_file_index, matched_file_path, matched_file_name) "
            "VALUES ('Game', 'ps2', 'linked', 1, 0, 'pack/file.zip', 'pack/file.zip');"
        )
        game_id = conn.execute("SELECT id FROM games;").fetchone()["id"]
        # Old mount path: the check must still map it to roms/ps2/Game.chd.
        conn.execute(
            "INSERT INTO export_files (target_id, game_id, disc_number, "
            "source_file, exported_file, file_size) VALUES (?, ?, 1, ?, ?, ?);",
            (
                "knulli-uuid",
                game_id,
                "source",
                "/media/old/card/roms/ps2/Game.chd",
                game.stat().st_size,
            ),
        )
        conn.commit()

    cfg = Config(
        targets={
            "card": TargetConfig(
                name="card", profile="knulli", mount_path=mount, uuid="knulli-uuid"
            )
        }
    )
    result = check_target(config=cfg, db_path=str(db_path))

    assert result.ok
    assert result.systems["ps2"]["files"] == 1
    assert not result.missing


def test_check_unknown_target_and_system(tmp_path: Path):
    cfg, db_path, mount, _ = _fixture(tmp_path)

    with pytest.raises(CheckError):
        check_target(target_name="missing", config=cfg, db_path=db_path)
    with pytest.raises(CheckError):
        check_target(system="nope", config=cfg, db_path=db_path)


def test_check_cli_json(tmp_path: Path, monkeypatch):
    cfg, db_path, mount, _ = _fixture(tmp_path)
    monkeypatch.setattr(check_module, "load_config", lambda: cfg)

    result = runner.invoke(app, ["tools", "check", "--json", "--db", db_path])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["target"] == "sd"
    assert payload["systems"]["ps2"]["files"] == 4


def test_check_cli_exits_one_on_corruption(tmp_path: Path, monkeypatch):
    cfg, db_path, mount, _ = _fixture(tmp_path)
    monkeypatch.setattr(check_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        check_module,
        "_default_runner",
        lambda cmd: (1, "Decompression error"),
    )

    result = runner.invoke(
        app, ["tools", "check", "--verify", "--json", "--db", db_path]
    )

    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["corrupt"]
