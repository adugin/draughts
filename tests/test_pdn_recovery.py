"""Regression tests for PDN tokenizer progress and replayable history exports."""

import subprocess
import sys

import pytest
from draughts.config import Color
from draughts.game.board import Board
from draughts.game.fen import board_to_fen, parse_fen
from draughts.game.gametree import GameTree
from draughts.game.pdn import (
    game_from_positions,
    json_to_pdn,
    load_pdn_file,
    parse_pdn,
    pdngame_to_string,
    square_to_xy,
)
from draughts.game.save import GameSave, save_game


def test_stray_delimiters_do_not_stall_or_truncate_movetext():
    # Limit the old infinite loop to a child process in case of regression.
    code = "from draughts.game.pdn import parse_pdn\nprint(*parse_pdn('1. 22-18 ] [ } 11-15 *')[0].moves)"
    result = subprocess.run(  # noqa: S603 - fixed code and interpreter
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=10, check=True
    )
    assert result.stdout.strip() == "22-18 11-15"


@pytest.mark.parametrize(
    ("text", "moves"),
    [
        ("1.22-18 11-15 *", ["22-18", "11-15"]),
        ("1...9-13 2.c3-d4 *", ["9-13", "c3-d4"]),
        ("1.22-18! (1.22-17)\u00a011-15 *", ["22-18", "11-15"]),
    ],
)
def test_compact_move_numbers(text, moves):
    [game] = parse_pdn(text)
    assert game.moves == moves


_CLOSED_START = "B:W10,11,18,19:B14"
_CLOSED_END = "W:W:B14"
_CLOSED_PATHS = ("14x7x16x23x14", "14x23x16x7x14")


def _closed_positions():
    return [parse_fen(fen)[0].to_position_string() for fen in (_CLOSED_START, _CLOSED_END)]


def test_closed_capture_migration_replays_all_landings(tmp_path):
    source = tmp_path / "game.json"
    target = tmp_path / "game.pdn"
    save_game(source, GameSave(start_color=Color.BLACK, positions=_closed_positions()))
    json_to_pdn(source, target)
    [game] = load_pdn_file(target)
    assert game.headers["SetUp"] == "1"
    assert game.headers["FEN"] == _CLOSED_START
    assert "1... 14x" in target.read_text(encoding="utf-8")
    [move] = game.moves
    assert move in _CLOSED_PATHS
    board, side = parse_fen(game.headers["FEN"])
    path = [square_to_xy(int(sq)) for sq in move.split("x")]
    assert path in board.get_captures(*path[0])
    board.execute_capture_path(path)
    assert board_to_fen(board, side.opponent) == _CLOSED_END


@pytest.mark.parametrize("path", _CLOSED_PATHS)
def test_original_tree_disambiguates_closed_capture(path):
    game = game_from_positions(_closed_positions(), Color.BLACK, GameTree.from_moves([path]))
    [reloaded] = parse_pdn(pdngame_to_string(game))
    assert reloaded.moves == [path]


def test_mismatched_tree_is_not_exported():
    tree = GameTree.from_moves(["22-18", "9-13"])
    tree.root.add_variation("22-17")
    game = game_from_positions(_closed_positions(), Color.BLACK, tree)
    assert game.tree is None
    assert game.moves[0] in _CLOSED_PATHS


@pytest.mark.parametrize("color", [Color.WHITE, Color.BLACK])
def test_setup_without_moves_survives_migration(tmp_path, color):
    source = tmp_path / "game.json"
    target = tmp_path / "game.pdn"
    board, _ = parse_fen(_CLOSED_START)
    save_game(source, GameSave(positions=[board.to_position_string()], start_color=color))
    json_to_pdn(source, target)
    [game] = load_pdn_file(target)
    assert game.headers["FEN"] == board_to_fen(board, color)
    assert game.moves == []


def test_missing_transition_cannot_silently_shift_subsequent_plies():
    with pytest.raises(ValueError, match="ply 1"):
        game_from_positions([Board().to_position_string(), *_closed_positions()], Color.WHITE)
