"""Tests for how a save names its map: relative to the program's folder, so
that a session loads wherever the program is started from, and on another
machine."""

import json
import os

import pytest

from Core.server import GameServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def program(tmp_path):
    """A program folder with a map in Maps/, and somewhere else to start from."""
    folder = tmp_path / "program"
    (folder / "Maps").mkdir(parents=True)
    (folder / "Savegames").mkdir()
    (folder / "Maps" / "cave.txt").write_text("1111\n1221\n")
    (tmp_path / "elsewhere").mkdir()
    return folder


def save_naming(folder, map_path):
    path = folder / "Savegames" / "session.json"
    path.write_text(json.dumps({"initiative": [], "map_path": map_path}))
    return str(path)


def load(folder, map_path, base_dir="program"):
    server = GameServer(
        snapshot_interval=0, base_dir=str(folder) if base_dir == "program" else base_dir
    )
    server.load_from_file(save_naming(folder, map_path))
    return server


def test_a_relative_path_is_taken_from_the_programs_folder(program, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path / "elsewhere")  # started from somewhere else
    server = load(program, "Maps/cave.txt")
    assert server.map_grid == [[1, 1, 1, 1], [1, 2, 2, 1]]
    assert server.map_path == str(program / "Maps" / "cave.txt")  # absolute inside


def test_without_a_program_folder_a_relative_path_is_taken_as_before(program, monkeypatch):
    monkeypatch.chdir(program)
    assert load(program, "Maps/cave.txt", base_dir=None).map_grid is not None
    monkeypatch.chdir(program / "Savegames")
    assert load(program, "Maps/cave.txt", base_dir=None).map_grid is None


@pytest.mark.parametrize(
    "written_elsewhere",
    [
        "/home/somebody/DungeonPy/Maps/cave.txt",  # another Linux machine
        "C:\\Users\\Somebody\\DungeonPy\\Maps\\cave.txt",  # a Windows machine
        "old_folder/cave.txt",  # the folder was reorganised
    ],
)
def test_a_path_that_leads_nowhere_is_found_by_name_in_the_maps_folder(
    program, tmp_path, monkeypatch, written_elsewhere
):
    monkeypatch.chdir(tmp_path / "elsewhere")
    server = load(program, written_elsewhere)
    assert server.map_grid is not None
    assert server.map_path == str(program / "Maps" / "cave.txt")


def test_an_absolute_path_that_exists_is_used_as_it_is(program, tmp_path):
    outside = tmp_path / "elsewhere" / "cave.txt"
    outside.write_text("111\n")
    server = load(program, str(outside))  # not the cave.txt in Maps/
    assert server.map_grid == [[1, 1, 1]]


def test_a_map_found_nowhere_keeps_its_name_in_the_save(program):
    server = load(program, "Maps/lost.txt")
    assert server.map_grid is None
    assert server.map_path == "Maps/lost.txt"
    out = str(program / "Savegames" / "again.json")
    server.save_to_file(out)
    assert json.load(open(out))["map_path"] == "Maps/lost.txt"


def test_a_save_without_a_map_loads_without_one(program):
    assert load(program, None).map_path is None
    assert load(program, 42).map_path is None  # junk in a hand-edited save


def test_a_map_inside_the_programs_folder_is_saved_relative_to_it(program):
    server = GameServer(snapshot_interval=0, base_dir=str(program))
    server.process_intent({"action": "load_map", "path": str(program / "Maps" / "cave.txt")})
    out = str(program / "Savegames" / "out.json")
    server.save_to_file(out)
    saved = json.load(open(out))["map_path"]
    assert saved == "Maps/cave.txt"  # no machine-specific folder, forward slashes
    # ...and it loads back, from anywhere
    again = GameServer(snapshot_interval=0, base_dir=str(program))
    again.load_from_file(out)
    assert again.map_grid is not None


def test_a_map_outside_the_programs_folder_keeps_its_full_path(program, tmp_path):
    outside = tmp_path / "elsewhere" / "cave.txt"
    outside.write_text("111\n")
    server = GameServer(snapshot_interval=0, base_dir=str(program))
    server.process_intent({"action": "load_map", "path": str(outside)})
    out = str(program / "Savegames" / "out.json")
    server.save_to_file(out)
    assert json.load(open(out))["map_path"] == str(outside)


def test_without_a_program_folder_the_path_is_saved_as_it_is(program):
    server = GameServer(snapshot_interval=0)
    server.process_intent({"action": "load_map", "path": str(program / "Maps" / "cave.txt")})
    out = str(program / "Savegames" / "out.json")
    server.save_to_file(out)
    assert json.load(open(out))["map_path"] == str(program / "Maps" / "cave.txt")


def test_a_map_loaded_by_a_relative_path_is_held_as_an_absolute_one(program, monkeypatch):
    monkeypatch.chdir(program)
    server = GameServer(snapshot_interval=0, base_dir=str(program))
    server.process_intent({"action": "load_map", "path": "Maps/cave.txt"})
    assert server.map_path == str(program / "Maps" / "cave.txt")


@pytest.mark.parametrize("save", ["combat_tracker_example.json", "open_map.json"])
def test_the_shipped_example_sessions_load_their_map_from_anywhere(
    save, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)  # e.g. started from a file manager
    server = GameServer(snapshot_interval=0, base_dir=ROOT)
    server.load_from_file(os.path.join(ROOT, "Savegames", save))
    assert server.map_grid, f"{save} did not find its map"
    saved = json.load(open(os.path.join(ROOT, "Savegames", save)))["map_path"]
    assert not os.path.isabs(saved)  # shipped saves name their map portably


def test_the_game_tells_the_server_where_the_program_is():
    import inspect

    from Core import game

    assert "base_dir=self.dir_path" in inspect.getsource(game.Game._init_dm)
