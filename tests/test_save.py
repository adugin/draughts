"""Tests for game save/load and session history."""

import json
from pathlib import Path

import pytest
from draughts.config import Color
from draughts.game.save import (
    GameSave,
    autosave,
    load_game,
    load_history,
    save_game,
    save_history,
)

INITIAL_POS = "bbbbbbbbbbbbnnnnnnnnwwwwwwwwwwww"


class TestGameSaveValidation:
    def test_defaults(self):
        gs = GameSave()
        assert gs.difficulty == 1
        assert gs.speed == 1
        assert gs.remind is True
        assert gs.sound_effect is False
        assert gs.pause == 0.75
        assert gs.positions == []
        assert gs.replay_positions == []

    def test_invalid_difficulty(self):
        with pytest.raises(ValueError, match="difficulty"):
            GameSave(difficulty=7)  # valid range is now 1-6

    def test_invalid_speed(self):
        with pytest.raises(ValueError, match="speed"):
            GameSave(speed=0)

    def test_invalid_pause(self):
        with pytest.raises(ValueError, match="pause"):
            GameSave(pause=10.0)

    def test_invalid_position_length(self):
        with pytest.raises(ValueError, match="positions"):
            GameSave(positions=["short"])

    @pytest.mark.parametrize("name", ["positions", "replay_positions"])
    @pytest.mark.parametrize("bad", [None, {}, INITIAL_POS, [None], ["?" + INITIAL_POS[1:], INITIAL_POS]])
    def test_checks_all_positions_before_returning_game(self, tmp_path, name, bad):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"positions": [INITIAL_POS], name: bad}), encoding="utf-8")
        with pytest.raises(ValueError, match=name):
            load_game(path)

    @pytest.mark.parametrize(
        "fields",
        [
            {"format_version": 999},
            {"format_version": 2.0},
            {"difficulty": True},
            {"difficulty": 1.5},
            {"speed": "1"},
            {"pause": False},
            {"pause": None},
            {"invert_color": "false"},
            {"remind": 0},
            {"sound_effect": "yes"},
            {"start_color": "g"},
            {"search_depth": True},
            {"search_depth": -1},
            {"search_depth": 17},
            {"unexpected": 1},
        ],
    )
    def test_bad_fields(self, tmp_path, fields):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"positions": [INITIAL_POS], **fields}), encoding="utf-8")
        with pytest.raises(ValueError):
            load_game(path)

    @pytest.mark.parametrize("data", [None, [], {}, "positions"])
    def test_invalid_root(self, tmp_path, data):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ValueError):
            load_game(path)


class TestSaveLoadRoundTrip:
    @pytest.mark.parametrize("difficulty", range(1, 7))
    def test_current_difficulty_and_starting_side(self, tmp_path, difficulty):
        path = tmp_path / "game.json"
        game = GameSave(difficulty=difficulty, start_color=Color.BLACK, search_depth=16, positions=[INITIAL_POS])
        save_game(path, game)
        loaded = load_game(path)
        assert loaded.start_color is Color.BLACK
        assert loaded == game

    @pytest.mark.parametrize(("legacy", "expected"), [(1, 3), (2, 4), (3, 5), (4, 4), (5, 5), (6, 6)])
    def test_migrates_unversioned_save_once(self, tmp_path, legacy, expected):
        path = tmp_path / "old.json"
        data = {"difficulty": legacy, "movie": [INITIAL_POS], "positions": [INITIAL_POS]}
        path.write_text(json.dumps(data), encoding="utf-8")
        game = load_game(path)
        assert game.start_color is Color.WHITE
        assert game.search_depth == 0
        assert game.replay_positions == [INITIAL_POS]
        assert game.difficulty == expected
        save_game(path, game)
        assert load_game(path).difficulty == expected

    def test_round_trip(self, tmp_path):
        gs = GameSave(
            difficulty=2,
            speed=3,
            remind=False,
            sound_effect=True,
            pause=1.5,
            positions=[INITIAL_POS, "bbbbbbbbbbbnnnnnnnnnwwwwwwwwwwww"],
            replay_positions=[INITIAL_POS],
        )
        path = tmp_path / "test.json"
        save_game(path, gs)
        loaded = load_game(path)

        assert loaded.difficulty == 2
        assert loaded.speed == 3
        assert loaded.remind is False
        assert loaded.sound_effect is True
        assert loaded.pause == 1.5
        assert loaded.positions == gs.positions
        assert loaded.replay_positions == gs.replay_positions

    def test_empty_save(self, tmp_path):
        gs = GameSave()
        path = tmp_path / "empty.json"
        save_game(path, gs)
        loaded = load_game(path)
        assert loaded.positions == []
        assert loaded.replay_positions == []

    def test_load_nonexistent_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_game(tmp_path / "does_not_exist.json")

    def test_creates_parent_dirs(self, tmp_path):
        path = tmp_path / "sub" / "dir" / "save.json"
        gs = GameSave()
        save_game(path, gs)
        loaded = load_game(path)
        assert loaded.difficulty == gs.difficulty


class TestAutosave:
    @pytest.mark.parametrize("failure", ["write", "replace"])
    def test_failed_autosave_keeps_previous_file(self, tmp_path, monkeypatch, failure):
        path = tmp_path / "autosave.json"
        original = GameSave(positions=[INITIAL_POS], difficulty=1)
        autosave(path, original)

        def fail_write(data, stream, **kwargs):
            stream.write('{"positions":')
            raise OSError("write failed")

        def fail_replace(source, target):
            raise OSError("replace failed")

        if failure == "write":
            monkeypatch.setattr(json, "dump", fail_write)
        else:
            monkeypatch.setattr(Path, "replace", fail_replace)
        with pytest.raises(OSError, match=failure):
            autosave(path, GameSave(difficulty=6))
        assert load_game(path) == original
        assert list(tmp_path.iterdir()) == [path]

    def test_autosave_round_trip(self, tmp_path):
        gs = GameSave(difficulty=3, speed=2, positions=[INITIAL_POS])
        path = tmp_path / "autosave.json"
        autosave(path, gs)
        loaded = load_game(path)
        assert loaded.difficulty == 3
        assert loaded.speed == 2
        assert loaded.positions == [INITIAL_POS]


class TestHistory:
    def test_history_round_trip(self, tmp_path):
        path = tmp_path / "history.json"
        save_history(path, "my_save.json", 1.25)
        filename, pause = load_history(path)
        assert filename == "my_save.json"
        assert pause == 1.25

    def test_history_load_nonexistent(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_history(tmp_path / "no_such_history.json")
