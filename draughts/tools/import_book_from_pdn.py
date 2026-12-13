"""Import opening moves from one or more PDN files into the OpeningBook.

Item #39 implementation. Full-feature binary book-format readers for
Kingsrow/Scan are not possible without access to those formats' specs;
instead we use the ubiquitous PDN (Portable Draughts Notation) as the
interchange format — every serious draughts engine or collection can
export PDN, and this importer is format-agnostic across sources.

Usage::

    python -m draughts.tools.import_book_from_pdn games.pdn --out book.json
    python -m draughts.tools.import_book_from_pdn *.pdn --plies 20 --merge existing.json

Each game in the input contributes its first ``--plies`` half-moves to
the book. Repeated (position, move) entries accumulate weight, so a
move that appears in 5 source games gets weight 5.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from pathlib import Path

from draughts.config import Color
from draughts.game.ai.book import OpeningBook
from draughts.game.ai.search import AIMove
from draughts.game.ai.tt import _zobrist_hash
from draughts.game.board import Board
from draughts.game.pdn import PDNGame, load_pdn_file
from draughts.game.replay import apply_pdn_move
from draughts.game.replay import parse_pdn_move as _parse_pdn_move  # noqa: F401 - compatibility

logger = logging.getLogger("draughts.import_book")


def import_games(
    games: list[PDNGame],
    *,
    plies: int = 16,
    book: OpeningBook | None = None,
) -> OpeningBook:
    """Merge opening plies from each game into ``book`` (or a fresh one).

    Returns the same book object so callers can chain import_games() calls.

    Honours the ``[SetUp "1"]`` + ``[FEN "..."]`` tag pair: games that
    carry a FEN start from that position with the FEN-supplied side to
    move. Ignoring these headers (as the pre-audit importer did) keyed
    every FEN game at the standard opening hash, corrupting both the
    hash-table lookups and the per-ply colour alternation.
    """
    from draughts.game.fen import parse_fen

    if book is None:
        book = OpeningBook()

    for g in games:
        board, color = _start_state_from_headers(g.headers, parse_fen)
        for move_str in g.moves[: max(0, plies)]:
            # The key belongs to the pre-move position. Commit the path only
            # after validating it and resolving any omitted capture landings.
            zhash = _zobrist_hash(board.grid, color)
            try:
                path = apply_pdn_move(board, move_str, color)
            except ValueError:
                logger.warning("Invalid move %r in game %r", move_str, g.headers.get("Event"))
                break
            kind = "capture" if "x" in move_str or ":" in move_str else "move"
            book.add(zhash, AIMove(kind=kind, path=path), weight=1)
            color = color.opponent
    return book


def _start_state_from_headers(
    headers: dict[str, str], parse_fen: Callable[[str], tuple[Board, Color]]
) -> tuple[Board, Color]:
    """Return (start_board, start_color) honouring SetUp/FEN tags."""
    if headers.get("SetUp") == "1":
        fen = headers.get("FEN", "").strip()
        if fen:
            try:
                return parse_fen(fen)
            except ValueError:
                logger.warning("Malformed FEN in game %r — using start position", headers.get("Event"))
    return Board(), Color.WHITE


def cli() -> int:
    parser = argparse.ArgumentParser(prog="import_book_from_pdn", description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="PDN files to import")
    parser.add_argument("--out", type=Path, required=True, help="output JSON book")
    parser.add_argument(
        "--plies",
        type=int,
        default=16,
        help="first N plies of each game to import (default 16)",
    )
    parser.add_argument("--merge", type=Path, help="start from an existing book.json and add on top")
    args = parser.parse_args()

    book = OpeningBook.load(args.merge) if args.merge else OpeningBook()
    total_games = 0
    for inp in args.inputs:
        games = load_pdn_file(inp)
        import_games(games, plies=args.plies, book=book)
        total_games += len(games)
        print(f"  {inp}: {len(games)} games", file=sys.stderr)

    book.save(args.out)
    print(
        f"Imported {total_games} games → {len(book)} positions, {book.total_moves()} (pos,move) pairs → {args.out}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(cli())
