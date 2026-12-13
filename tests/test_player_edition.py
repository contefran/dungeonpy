"""Tests for the player edition: the same program packaged without maps and
saves, recognised by a marker file, which only connects to a DM's session."""

import os
import re

import pytest

import run_dnd_py
from run_dnd_py import PLAYER_EDITION_MARKER, _is_player_edition, _parse_args

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_marker_file_makes_a_player_edition(tmp_path):
    assert not _is_player_edition(str(tmp_path))
    (tmp_path / PLAYER_EDITION_MARKER).write_text("")
    assert _is_player_edition(str(tmp_path))


def test_the_source_tree_is_not_a_player_edition():
    assert not os.path.exists(os.path.join(ROOT, PLAYER_EDITION_MARKER))


def test_the_full_package_starts_as_dm_unless_told_otherwise():
    assert _parse_args([]).mode == "dm"
    assert _parse_args(["--mode", "player", "--name", "Alice"]).mode == "player"


def test_the_player_edition_starts_as_a_player():
    args = _parse_args(["--name", "Alice", "--host", "10.0.0.2"], player_only=True)
    assert (args.mode, args.name, args.host) == ("player", "Alice", "10.0.0.2")
    assert _parse_args(["--mode", "player"], player_only=True).mode == "player"


def test_the_player_edition_refuses_to_host(capsys):
    with pytest.raises(SystemExit) as stop:
        _parse_args(["--mode", "dm"], player_only=True)
    assert stop.value.code == 2
    assert "player edition" in capsys.readouterr().err


def test_the_launcher_is_told_which_edition_it_is(monkeypatch, tmp_path):
    seen = {}

    def fake_launcher(player_only=False):
        seen["player_only"] = player_only
        return None  # as if the dialog was cancelled

    monkeypatch.setattr(run_dnd_py, "_run_launcher", fake_launcher)
    monkeypatch.setattr(run_dnd_py, "_load_fonts", lambda _dir: None)
    monkeypatch.setattr(run_dnd_py.sys, "argv", ["dungeonpy"])

    monkeypatch.setattr(run_dnd_py, "_DEFAULT_DIR", str(tmp_path) + os.sep)
    run_dnd_py.main()
    assert seen == {"player_only": False}

    (tmp_path / PLAYER_EDITION_MARKER).write_text("")
    run_dnd_py.main()
    assert seen == {"player_only": True}


# ------------------------------------------------------------ the packaging
# The player edition must never hold a map or a save.  Both build recipes
# stage it from the bare program, before those are added to the full package.


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def staging_lines(text):
    """The recipe lines that put something into the player edition."""
    return [
        line.strip()
        for line in text.splitlines()
        if re.search(r"dungeonpy-player|\$PLAYER", line)
        and not line.strip().startswith(("#", "echo", "test ", "zip ", "Compress-Archive"))
        and "artifact" not in line
    ]


@pytest.mark.parametrize(
    "recipe", [("build.sh",), (".github", "workflows", "build.yml")]
)
def test_nothing_puts_maps_or_saves_into_the_player_edition(recipe):
    lines = staging_lines(read(*recipe))
    assert lines, "the recipe no longer builds a player edition"
    assert any(PLAYER_EDITION_MARKER in line for line in lines)
    assert any("Assets" in line for line in lines)
    for line in lines:
        assert "Maps" not in line and "Savegames" not in line, line


def test_the_local_build_stages_the_player_edition_before_adding_maps():
    text = read("build.sh")
    assert text.index('cp -r "$DIST" "$PLAYER"') < text.index("cp -r Maps")
    assert text.index('cp -r "$DIST" "$PLAYER"') < text.index("Savegames/")


def test_the_release_stages_the_player_edition_before_adding_maps_and_checks_it():
    text = read(".github", "workflows", "build.yml")
    assert text.index("Stage player edition (Linux)") < text.index("Stage assets (Linux)")
    assert text.index("Stage player edition (Windows)") < text.index(
        "Stage assets (Windows)"
    )
    assert "test ! -e dist/dungeonpy-player/Maps" in text
    assert "test ! -e dist/dungeonpy-player/Savegames" in text
    assert text.count("${{ matrix.player_artifact }}.zip") >= 4  # zipped, uploaded, released
