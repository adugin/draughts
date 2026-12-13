"""Replay a PDN main line against the same legal moves as the board UI."""

from __future__ import annotations

from draughts.config import Color
from draughts.game.board import Board
from draughts.game.fen import parse_fen
from draughts.game.pdn import PDNGame, notation_to_pdn_move, square_to_xy


def parse_pdn_move(move: str) -> tuple[str, list[tuple[int, int]]]:
    """Decode numeric or algebraic PDN without applying it to a board."""
    token = notation_to_pdn_move(move) if move[:1].isalpha() else move
    capture = "x" in token
    path = [square_to_xy(int(sq)) for sq in token.split("x" if capture else "-")]
    if len(path) < 2 or (not capture and len(path) != 2):
        raise ValueError(f"Invalid move {move!r}")
    return ("capture" if capture else "move"), path


def apply_pdn_move(board: Board, move: str, turn: Color | None = None) -> list[tuple[int, int]]:
    """Validate the move, apply it and return all landings, including omitted ones."""
    kind, path = parse_pdn_move(move)
    source = path[0]
    piece = board.piece_at(*source)
    color = Color.WHITE if Board.is_white(piece) else Color.BLACK
    if not piece or (turn is not None and turn != color):
        raise ValueError(f"Invalid source for {move!r}")
    if kind == "capture":
        legal = board.get_captures(*source)
        if path not in legal:
            # Short notation omits intermediate landings. Never guess
            # between multiple ways to reach the same destination.
            matches = [p for p in legal if len(path) == 2 and p[-1] == path[-1]]
            if len(matches) != 1:
                raise ValueError(f"Invalid or ambiguous capture {move!r}")
            path = matches[0]
        board.execute_capture_path(path)
    else:
        if path[1] not in board.get_valid_moves(*source) or board.has_any_capture(color):
            raise ValueError(f"Invalid move {move!r}")
        board.execute_move(*source, *path[1])
    return path


def replay_pdn_game(game: PDNGame) -> tuple[list[str], Color]:
    """Build the entire history locally so a failed import is reversible."""
    if game.headers.get("SetUp") == "1":
        board, start = parse_fen(game.headers.get("FEN", ""))
    else:
        board, start = Board(), Color.WHITE
    positions = [board.to_position_string()]
    turn = start
    for ply, move in enumerate(game.moves, 1):
        try:
            apply_pdn_move(board, move, turn)
        except ValueError as exc:
            raise ValueError(f"PDN, полуход {ply}. Недопустимый или неоднозначный ход {move!r}.") from exc
        positions.append(board.to_position_string())
        turn = turn.opponent
    return positions, start
