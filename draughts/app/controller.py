"""Game controller — ties together Board, AI, UI, and saves.

Central coordinator managing game state, turn logic, player input
validation, AI execution (in a worker thread), and save/load.
"""

from __future__ import annotations

import logging
from collections import Counter
from itertools import pairwise
from typing import ClassVar

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from draughts.config import AUTOSAVE_FILENAME, BOARD_SIZE, Color, GameSettings, get_data_dir
from draughts.game.ai import AIEngine, AIMove, _zobrist_hash
from draughts.game.board import Board
from draughts.game.gametree import GameTree
from draughts.game.pdn import PDNGame, game_from_positions, load_pdn_file, write_pdn
from draughts.game.pdn import _infer_pdn_move as _infer_pdn_move_from_boards  # noqa: F401 - compatibility
from draughts.game.replay import apply_pdn_move as _apply_pdn_move  # noqa: F401 - compatibility
from draughts.game.replay import replay_pdn_game
from draughts.game.save import GameSave, autosave, load_game, save_game

logger = logging.getLogger("draughts.controller")


class AIWorker(QObject):
    """Runs AI computation in a background thread."""

    finished = pyqtSignal(object, int)  # (AIMove | None, generation)

    def __init__(
        self,
        board: Board,
        engine: AIEngine,
        generation: int,
        game_position_hashes: frozenset[int] | None = None,
    ):
        super().__init__()
        self._board = board
        self._engine = engine
        self._generation = generation
        self._game_position_hashes = game_position_hashes

    def run(self):
        try:
            result = self._engine.find_move(
                self._board.copy(),
                game_position_hashes=self._game_position_hashes,
            )
        except Exception:
            logger.exception("AI crashed during find_move")
            result = None
        self.finished.emit(result, self._generation)


class GameController(QObject):
    """Central game logic controller.

    Signals:
        board_changed: board was updated, UI should repaint
        turn_changed: whose turn it is now ('w' or 'b')
        game_over: (message) — game ended
        ai_thinking: (bool) — AI started/finished thinking
        selection_changed: (x, y) or (None, None) — piece selection changed
        capture_highlights_changed: list of (x, y) — multi-capture intermediate squares
    """

    board_changed = pyqtSignal()
    turn_changed = pyqtSignal(str)
    game_over = pyqtSignal(str)
    message_changed = pyqtSignal(str)
    ai_thinking = pyqtSignal(bool)
    selection_changed = pyqtSignal(object, object)
    capture_highlights_changed = pyqtSignal(list)
    capture_hint = pyqtSignal(list)  # [(x, y), ...] — pieces that must capture (pulse animation)
    last_move_changed = pyqtSignal(object)  # tuple[tuple,tuple] | None — last move highlight
    hint_ready = pyqtSignal(object, str)  # (squares: list[tuple], message: str) — D16 hint

    def __init__(self, parent=None):
        super().__init__(parent)
        self.board = Board()
        self.settings = GameSettings()

        # Game state
        self._current_turn: Color = Color.WHITE
        # Side that moved first in THIS game — used by jump_to_ply to
        # flip turns consistently regardless of which colour started
        # (HIGH-01 fix: FEN-loaded PDN can start with Black to move).
        self._game_start_color: Color = Color.WHITE
        self._computer_color: Color = Color.BLACK
        self._player_color: Color = Color.WHITE
        self._selected: tuple[int, int] | None = None
        self._capture_path: list[tuple[int, int]] = []

        # History
        self._positions: list[str] = []
        self._replay_history: list[str] = []
        self._ply_count: int = 0
        self._game_started: bool = False
        self._position_counts: dict[str, int] = {}
        # Optional game tree carried along with the game — populated by
        # load_game_from_pdn so that re-export preserves variations and
        # annotations (M5.b). None means "no imported tree"; save then
        # falls back to inferring the main line from _positions.
        self._game_tree: GameTree | None = None
        self._pdn_headers: dict[str, str] = {}

        # Draw rule counters (FMJD)
        self._quiet_plies: int = 0  # plies without captures or pawn moves
        self._kings_only_plies: int = 0  # plies where all pieces are kings

        # AI thread
        self._ai_thread: QThread | None = None
        self._ai_worker: AIWorker | None = None
        # Pending (still-alive) AI threads/workers from prior generations that
        # were invalidated by flip_sides. Python refs are held here so neither
        # Qt nor GC collects them until their natural finish + deleteLater.
        self._pending_ai: list[tuple[QThread, AIWorker]] = []
        # Generation token — incremented when the in-flight AI result must
        # be discarded (flip sides). Stale workers emit against an old token
        # and _on_ai_finished silently ignores them.
        self._ai_generation: int = 0

        # Record initial position
        pos = self.board.to_position_string()
        self._positions.append(pos)
        self._replay_history.append(pos)
        self._position_counts[pos] = 1

    # --- New game ---

    def new_game(self):
        """Reset everything for a new game from the standard starting position."""
        self.new_game_from_position(Board(), Color.WHITE)

    def new_game_from_position(self, board: Board, turn: Color):
        """Start from the editor, a pasted FEN or the ordinary opening."""
        self._replace_game([board.to_position_string()], turn)

    def invalidate_ai(self) -> None:
        """Detach the worker without blocking Qt. Its late result only cleans up."""
        self._ai_generation += 1
        if self._ai_thread is not None and self._ai_worker is not None:
            self._pending_ai.append((self._ai_thread, self._ai_worker))
        self._ai_thread = None
        self._ai_worker = None
        self.ai_thinking.emit(False)
        self.message_changed.emit("")

    def _replace_game(
        self,
        positions: list[str],
        start_color: Color,
        *,
        replay: list[str] | None = None,
        tree: GameTree | None = None,
        headers: dict[str, str] | None = None,
        start_ai: bool = True,
    ) -> None:
        """Install a fully decoded game. Database browsing keeps the engine idle."""
        self.invalidate_ai()
        self._player_color = Color.BLACK if self.settings.invert_color else Color.WHITE
        self._computer_color = self._player_color.opponent
        self._positions = positions
        self._replay_history = replay or positions.copy()
        self._game_tree = tree
        self._pdn_headers = dict(headers or {})
        self._game_start_color = start_color
        self.board = Board(empty=True)
        self._restore_ply(len(positions) - 1)
        if (
            start_ai
            and self._current_turn == self._computer_color
            and self.board.check_game_over(
                self._position_counts,
                quiet_plies=self._quiet_plies,
                kings_only_plies=self._kings_only_plies,
            )
            is None
        ):
            self._start_computer_turn()

    def _restore_ply(self, ply: int) -> None:
        """Restore all state derived from the active history, excluding future moves."""
        self._ply_count = ply
        self._current_turn = self._game_start_color if ply % 2 == 0 else self._game_start_color.opponent
        self._game_started = ply > 0 or self._game_start_color == Color.BLACK
        self._selected = None
        self._capture_path = []
        history = self._positions[: ply + 1]
        self.board.load_from_position_string(history[-1])
        self._position_counts = Counter(history)
        self._quiet_plies = self._kings_only_plies = 0
        for before, after in pairwise(history):
            # Captures increase the empty-square count even when the mover
            # returns to its source. A promotion also vacates a pawn square.
            self._update_draw_counters(
                after.count("n") > before.count("n"),
                was_pawn_move=any(a in "bw" and a != b for a, b in zip(before, after, strict=True)),
                position=after,
            )
        self.last_move_changed.emit(None)
        self.board_changed.emit()
        self.turn_changed.emit(self._current_turn)
        self.selection_changed.emit(None, None)
        self.capture_highlights_changed.emit([])

    def _truncate_history(self, ply: int) -> None:
        del self._positions[ply + 1 :]
        del self._replay_history[ply + 1 :]
        self._game_tree = None
        self._pdn_headers.clear()

    def _record_move(self, was_capture: bool, was_pawn_move: bool) -> None:
        """Commit a player or engine move, replacing any abandoned continuation."""
        self._truncate_history(self._ply_count)
        self._ply_count += 1
        self._game_started = True
        self._current_turn = self._current_turn.opponent
        pos = self.board.to_position_string()
        self._update_draw_counters(was_capture, was_pawn_move=was_pawn_move, position=pos)
        self._positions.append(pos)
        self._replay_history.append(pos)
        self._position_counts[pos] = self._position_counts.get(pos, 0) + 1

    # --- Player input ---

    def on_cell_left_click(self, x: int, y: int):
        """Handle left-click on board cell.

        Input model (matches lidraughts/CheckerBoard):
        - Click own piece → select it (clears any partial capture path)
        - Click empty square → try to move/capture there
        - Multi-capture disambiguation is automatic via _try_capture_move:
          if the click is an intermediate point, the path extends;
          if it's a final point, the capture executes.
        """
        if self._current_turn != self._player_color:
            return
        if self._ai_thread is not None:
            return

        piece = self.board.piece_at(x, y)

        if self._selected is None:
            if self._is_player_piece(piece):
                self._select_piece(x, y)
            return

        sx, sy = self._selected

        # Click on own piece → reselect (always allowed, even mid-capture)
        if self._is_player_piece(piece) and (x, y) != (sx, sy):
            self._select_piece(x, y)
            return

        # A capture can return to its origin. The mover is still drawn
        # there until the player has selected the whole path.
        if piece == Board.EMPTY or (self._capture_path and (x, y) == (sx, sy)):
            self._try_move(sx, sy, x, y)

    def on_cell_right_click(self, x: int, y: int):
        """Right-click in game mode: deselect piece and clear capture path."""
        if self._selected is not None:
            self._selected = None
            self._capture_path = []
            self.selection_changed.emit(None, None)
            self.capture_highlights_changed.emit([])

    def _is_player_piece(self, piece: int) -> bool:
        is_player = self.board.is_white(piece) if self._player_color == Color.WHITE else self.board.is_black(piece)
        return bool(is_player)

    def _select_piece(self, x: int, y: int):
        """Select a piece for moving."""
        if self.board.has_any_capture(self._player_color):
            captures = self.board.get_captures(x, y)
            if not captures:
                if self.settings.remind:
                    self._find_and_signal_capture()
                return

        self._selected = (x, y)
        self._capture_path = []
        self.selection_changed.emit(x, y)
        self.capture_highlights_changed.emit([])

    def _find_and_signal_capture(self):
        """Find pieces that must capture and signal them with pulse animation."""
        must_capture = []
        for y in range(BOARD_SIZE):
            for x in range(BOARD_SIZE):
                piece = self.board.piece_at(x, y)
                if self._is_player_piece(piece) and self.board.get_captures(x, y):
                    must_capture.append((x, y))
        if must_capture:
            notation = ", ".join(Board.pos_to_notation(x, y) for x, y in must_capture)
            self.message_changed.emit(
                f"{'Шашка' if len(must_capture) == 1 else 'Шашки'} {notation} {'должна' if len(must_capture) == 1 else 'должны'} бить!"
            )
            self.capture_hint.emit(must_capture)

    def _try_move(self, sx: int, sy: int, tx: int, ty: int):
        """Try to execute a move from (sx, sy) to (tx, ty)."""
        if self.board.has_any_capture(self._player_color):
            self._try_capture_move(sx, sy, tx, ty)
        else:
            self._try_normal_move(sx, sy, tx, ty)

    def _try_normal_move(self, sx: int, sy: int, tx: int, ty: int):
        """Try a non-capture move."""
        valid_moves = self.board.get_valid_moves(sx, sy)
        if (tx, ty) not in valid_moves:
            return

        # Sample mover type BEFORE mutation: FMJD no-progress resets
        # on pawn advances and execute_move wipes the source square.
        was_pawn_move = not Board.is_king(self.board.piece_at(sx, sy))
        notation = f"{Board.pos_to_notation(sx, sy)}-{Board.pos_to_notation(tx, ty)}"
        self.board.execute_move(sx, sy, tx, ty)
        self._finish_player_move(
            notation,
            from_sq=(sx, sy),
            to_sq=(tx, ty),
            was_capture=False,
            was_pawn_move=was_pawn_move,
        )

    def _try_capture_move(self, sx: int, sy: int, tx: int, ty: int):
        """Try a capture move."""
        full_path = [*self._capture_path, (tx, ty)] if self._capture_path else [(sx, sy), (tx, ty)]

        captures = self.board.get_captures(sx, sy)
        matching = [p for p in captures if p[: len(full_path)] == full_path and len(p) == len(full_path)]

        if not matching:
            partial = [p for p in captures if len(p) > len(full_path) and p[: len(full_path)] == full_path]
            if partial:
                if not self._capture_path:
                    self._capture_path = [(sx, sy), (tx, ty)]
                else:
                    self._capture_path.append((tx, ty))
                self.capture_highlights_changed.emit(self._capture_path[1:])
                return
            return

        best_path = matching[0]
        # Sample mover type BEFORE execute_capture_path clears the source.
        was_pawn_move = not Board.is_king(self.board.piece_at(best_path[0][0], best_path[0][1]))
        self.board.execute_capture_path(best_path)

        notation = ":".join(Board.pos_to_notation(x, y) for x, y in best_path)
        self._finish_player_move(
            notation,
            from_sq=best_path[0],
            to_sq=best_path[-1],
            was_capture=True,
            was_pawn_move=was_pawn_move,
        )

    def _finish_player_move(
        self,
        notation: str,
        from_sq: tuple[int, int] | None = None,
        to_sq: tuple[int, int] | None = None,
        was_capture: bool = False,
        was_pawn_move: bool = False,
    ):
        """Finalize player's move — record, switch turns, start AI."""
        self._record_move(was_capture, was_pawn_move)
        self._selected = None
        self._capture_path = []

        if from_sq is not None and to_sq is not None:
            self.last_move_changed.emit((from_sq, to_sq))

        self.board_changed.emit()
        self.selection_changed.emit(None, None)
        self.capture_highlights_changed.emit([])

        if self._check_game_over():
            return

        self._do_autosave()

        self.turn_changed.emit(self._current_turn)
        self._start_computer_turn()

    # --- Computer turn ---

    def _compute_repeated_game_hashes(self) -> frozenset[int]:
        """Return Zobrist hashes of game positions that already appeared >= 2 times.

        Decodes each string in ``self._positions`` back into a Board, infers
        the side to move from index parity (starting from
        ``self._game_start_color``) and computes its Zobrist hash. The set
        of hashes with count >= 2 is then passed to the AI so it treats
        entering any such position during search as a 3-fold-repetition
        draw instead of a winning leaf.

        Called only once per AI turn (not in any hot path), so the O(N)
        decode cost is acceptable — N is the game length, usually <200.
        """
        counts: dict[int, int] = {}
        start = self._game_start_color
        for i, s in enumerate(self._positions[: self._ply_count + 1]):
            turn_i = start if i % 2 == 0 else start.opponent
            tmp = Board(empty=True)
            tmp.load_from_position_string(s)
            h = _zobrist_hash(tmp.grid, turn_i)
            counts[h] = counts.get(h, 0) + 1
        return frozenset(h for h, c in counts.items() if c >= 2)

    def _start_computer_turn(self):
        """Start the AI computation in a background thread.

        The worker carries the current generation token. If flip_sides()
        bumps the token before the worker finishes, its result is discarded
        in _on_ai_finished.
        """
        generation = self._ai_generation
        self._ai_thread = QThread()
        engine = AIEngine(
            difficulty=self.settings.difficulty,
            color=self._computer_color,
            search_depth=self.settings.search_depth,
            use_book=self.settings.use_opening_book,
            use_bitbase=self.settings.use_endgame_bitbase,
            hash_size_mb=self.settings.hash_size_mb,
        )
        # Feed the AI the set of positions already seen twice in this
        # game so it refuses to walk into a 3-fold repetition when a
        # non-repeating alternative is available (QA-FIX for P2).
        game_hashes = self._compute_repeated_game_hashes()
        self._ai_worker = AIWorker(
            self.board,
            engine,
            generation,
            game_position_hashes=game_hashes if game_hashes else None,
        )
        self._ai_worker.moveToThread(self._ai_thread)
        self._ai_thread.started.connect(self._ai_worker.run)
        self._ai_worker.finished.connect(self._on_ai_finished)
        self._ai_thread.start()
        self.message_changed.emit("Думаю...")
        self.ai_thinking.emit(True)

    def _on_ai_finished(self, result: AIMove | None, generation: int):
        """Handle AI computation result."""
        # Stale result (flip_sides was called while AI was thinking). Clean up
        # the stale thread here — don't touch self._ai_thread/_ai_worker which
        # may already point to a new worker started after the flip.
        if generation != self._ai_generation:
            logger.debug("Ignoring stale AI result (worker gen=%d, current=%d)", generation, self._ai_generation)
            # Look up the stale thread/worker from _pending_ai by stored
            # generation — authoritative source. self.sender() may return
            # None during C++-object teardown (M4), in which case without
            # this fallback the thread would leak and pending_ai would not
            # be drained for this generation.
            stale_entries = [(t, w) for (t, w) in self._pending_ai if w._generation == generation]
            for thread, worker in stale_entries:
                if thread is not None:
                    thread.quit()
                    thread.wait()
                if worker is not None:
                    worker.deleteLater()
                if thread is not None:
                    thread.deleteLater()
            # Remove from pending list. Compare by stored generation — relying
            # on identity (w is not worker) is unsafe because self.sender()
            # may return a different Python wrapper for the same C++ QObject
            # than the one originally stashed (BUG-6).
            self._pending_ai = [(t, w) for (t, w) in self._pending_ai if w._generation != generation]
            return
        try:
            self._on_ai_finished_inner(result)
        except Exception:
            logger.exception("CRASH in _on_ai_finished")

    def _on_ai_finished_inner(self, result: AIMove | None):
        if self._ai_thread is not None:
            self._ai_thread.quit()
            self._ai_thread.wait()
            if self._ai_worker is not None:
                self._ai_worker.deleteLater()
            self._ai_thread.deleteLater()
            self._ai_worker = None
            self._ai_thread = None

        self.ai_thinking.emit(False)
        self.message_changed.emit("")
        if result is None:
            self.game_over.emit("Вы выиграли!")
            return

        ai_from = result.path[0]
        ai_to = result.path[-1]

        # Sample mover type BEFORE mutation so the no-progress counter
        # resets on AI pawn advances, not just captures.
        was_pawn_move = not Board.is_king(self.board.piece_at(ai_from[0], ai_from[1]))

        if result.kind == "capture":
            self.board.execute_capture_path(result.path)
        elif result.kind in ("move", "sacrifice"):
            x1, y1 = result.path[0]
            x2, y2 = result.path[1]
            self.board.execute_move(x1, y1, x2, y2)
        else:
            logger.warning(f"Unknown AI move kind: {result.kind}")
            return

        self._record_move(result.kind == "capture", was_pawn_move)
        self.last_move_changed.emit((ai_from, ai_to))
        self.board_changed.emit()
        self.turn_changed.emit(self._current_turn)

        if self._check_game_over():
            return

        self._do_autosave()

    # --- Resign ---

    def resign(self) -> None:
        """Resign the game on behalf of the player.

        Emits game_over with a loss message and invalidates any in-flight
        AI worker. Safe at any point — during AI thinking, mid-capture
        selection, or on the player's turn. No-op if the game is already
        over (Board.check_game_over returns non-None).
        """
        # Already over — ignore.
        if (
            self.board.check_game_over(
                self._position_counts,
                quiet_plies=self._quiet_plies,
                kings_only_plies=self._kings_only_plies,
            )
            is not None
        ):
            return

        self.invalidate_ai()

        # Clear transient UI state.
        self._selected = None
        self._capture_path = []

        self.selection_changed.emit(None, None)
        self.capture_highlights_changed.emit([])
        self.game_over.emit("Вы сдались.")

    # --- Flip sides ---

    def flip_sides(self) -> None:
        """Swap player/computer colors in the middle of a game.

        Allowed only on the player's turn (D36). Pressing while AI is
        thinking is a no-op with a brief status hint — this prevents the
        spam scenario where repeated Ctrl+F makes the AI play both sides.
        After swap, the AI answers once (because _current_turn is now its
        color), and the next swap is blocked until AI finishes and control
        returns to the player.

        The board position, PDN-level move history, position counts, draw
        counters and ply count are absolute and remain untouched: the
        partition keeps playing from the same position with the same side
        to move. Only the role bindings ("which color does the human play")
        swap.

        No-op when the game is over.
        """
        if (
            self.board.check_game_over(
                self._position_counts,
                quiet_plies=self._quiet_plies,
                kings_only_plies=self._kings_only_plies,
            )
            is not None
        ):
            return

        # Guard (D36): only on the player's turn. Prevents swap-spam from
        # turning the game into AI-vs-AI.
        if self._current_turn != self._player_color:
            self.message_changed.emit("Дождитесь хода AI")
            return

        # Guard (BUG-5): block while the player is mid multi-capture selection.
        # The partial path would be silently dropped otherwise — confusing UX.
        if self._capture_path:
            self.message_changed.emit("Сначала завершите взятие")
            return

        self.invalidate_ai()

        # Swap role bindings. _current_turn (absolute side-to-move) is untouched.
        self._player_color, self._computer_color = self._computer_color, self._player_color
        self.settings.invert_color = self._player_color == Color.BLACK

        # Clear UI state tied to the former player.
        self._selected = None
        self._capture_path = []

        self.selection_changed.emit(None, None)
        self.capture_highlights_changed.emit([])
        self.last_move_changed.emit(None)
        self.board_changed.emit()
        self.turn_changed.emit(self._current_turn)

        # Persist new invert_color via autosave so --resume is consistent
        # with the user's current orientation (BUG-9).
        self._do_autosave()

        if self._current_turn == self._computer_color:
            self._start_computer_turn()

    # --- Undo ---

    def undo_move(self):
        """Undo the last move pair (player + computer). Available at all levels (D17).

        Normally undoes 2 plies (player move + AI response). If only 1 ply
        has been played (player moved but AI hasn't responded, or a game
        started from the editor), undoes that single ply.
        """
        if self._ply_count < 1:
            return
        if self._ai_thread is not None:
            return

        target = max(0, self._ply_count - 2)
        self._truncate_history(target)
        self._restore_ply(target)
        self._do_autosave()
        if self._current_turn == self._computer_color:
            self._start_computer_turn()

    # --- Jump to arbitrary ply (tree navigation) ---

    def jump_to_ply(self, ply: int) -> None:
        """Jump to a specific ply in the main-line position history.

        Used by the variation tree pane to let the user click a node and
        load that position. Does NOT clear the game tree — the board just
        rewinds / fast-forwards along the linear history.  Blocked while
        AI is thinking (we'd race with its move application).

        Args:
            ply: zero-based index into ``self._positions``. Clamped.
        """
        if self._ai_thread is not None:
            return
        if not self._positions:
            return
        target = max(0, min(int(ply), len(self._positions) - 1))
        self._restore_ply(target)

    # --- Draw counters (FMJD endgame rules) ---

    def _update_draw_counters(
        self, was_capture: bool, *, was_pawn_move: bool = False, position: str | None = None
    ) -> None:
        """Update quiet-move and kings-only counters after a half-move.

        FMJD no-progress rule resets on captures OR pawn advances. The
        previous implementation keyed off ``has_pawns`` (whether any
        pawn currently remains on the board) which only blocks the
        counter from advancing while pawns exist but does NOT reset it
        when a pawn actually moves — so a 30-move quiet phase with
        still-immobile pawns could incorrectly terminate the game.
        """
        if was_capture or was_pawn_move:
            self._quiet_plies = 0
        else:
            self._quiet_plies += 1

        # Kings-only plies: count consecutive plies where all pieces are kings
        pos = position or self.board.to_position_string()
        if "b" in pos or "w" in pos:
            self._kings_only_plies = 0
        else:
            self._kings_only_plies += 1

    # --- Game over ---

    _DRAW_MESSAGES: ClassVar[dict[str, str]] = {
        "draw_repetition": "Ничья — троекратное повторение позиции.",
        "draw_endgame": "Ничья — недостаточно материала.",
        "draw_kings_only": "Ничья — 15 ходов только дамками без взятий.",
        "draw_no_progress": "Ничья — 30 ходов без взятий и движения шашек.",
    }

    def _check_game_over(self) -> bool:
        """Check if the game is over. Emit game_over signal if so.

        Delegates to Board.check_game_over() — the single source of truth
        for game-over rules shared with HeadlessGame.
        """
        result = self.board.check_game_over(
            self._position_counts,
            quiet_plies=self._quiet_plies,
            kings_only_plies=self._kings_only_plies,
        )
        if result is None:
            return False

        winner, reason = result
        if winner is None:
            msg = self._DRAW_MESSAGES.get(reason, "Ничья.")
            self.game_over.emit(msg)
        elif winner == self._player_color:
            self.game_over.emit("Вы выиграли!")
        else:
            self.game_over.emit("Вы проиграли!")
        return True

    # --- Save / Load ---

    def _snapshot(self) -> GameSave:
        """A JSON resume point ends at the displayed position."""
        return GameSave(
            difficulty=self.settings.difficulty,
            remind=self.settings.remind,
            pause=self.settings.pause,
            invert_color=self.settings.invert_color,
            search_depth=self.settings.search_depth,
            start_color=self._game_start_color,
            positions=self._positions[: self._ply_count + 1],
            replay_positions=self._replay_history[: self._ply_count + 1],
        )

    def save_current_game(self, filepath: str) -> None:
        save_game(filepath, self._snapshot())

    def open_game(self, filepath: str) -> None:
        """Use the same file selection rules for startup and the Open dialog."""
        if filepath.lower().endswith(".pdn"):
            self.load_game_from_pdn(filepath)
        else:
            self.load_saved_game(filepath)

    def load_saved_game(self, filepath: str) -> None:
        gs = load_game(filepath)
        self.settings.difficulty = gs.difficulty
        self.settings.remind = gs.remind
        self.settings.pause = gs.pause
        self.settings.invert_color = gs.invert_color
        self.settings.search_depth = gs.search_depth
        self._replace_game(gs.positions or [Board().to_position_string()], gs.start_color, replay=gs.replay_positions)

    def save_game_as_pdn(self, filepath: str) -> None:
        """PDN exports the entire main line, even when browsing an earlier move."""
        game = game_from_positions(self._positions, self._game_start_color, self._game_tree)
        # An unmodified imported game may have ended by resignation or
        # agreement, which cannot be inferred from its last board alone.
        game.headers.update({k: v for k, v in self._pdn_headers.items() if k not in {"GameType", "SetUp", "FEN"}})
        write_pdn([game], filepath)

    def load_game_from_pdn(self, filepath: str) -> None:
        games = load_pdn_file(filepath)
        if not games:
            raise ValueError(f"No games found in PDN file: {filepath}")
        self.load_pdn_game(games[0])

    def load_pdn_game(self, game: PDNGame, *, start_ai: bool = True) -> None:
        positions, start_color = replay_pdn_game(game)
        self._replace_game(
            positions, start_color, tree=game.tree, headers=game.headers, start_ai=start_ai and game.result == "*"
        )

    def _do_autosave(self) -> None:
        try:
            autosave(str(get_data_dir() / AUTOSAVE_FILENAME), self._snapshot())
        except Exception:
            logger.warning("Autosave failed", exc_info=True)

    # --- Properties ---

    @property
    def current_turn(self) -> Color:
        return self._current_turn

    @property
    def player_color(self) -> Color:
        return self._player_color

    @property
    def computer_color(self) -> Color:
        return self._computer_color

    @property
    def replay_history(self) -> list[str]:
        return list(self._replay_history)

    @property
    def can_undo(self) -> bool:
        """Undo is available at all difficulty levels (D17)."""
        return self._ply_count >= 1

    @property
    def can_save(self) -> bool:
        return self._ply_count >= 1

    @property
    def is_thinking(self) -> bool:
        """True while the AI background thread is running."""
        return self._ai_thread is not None

    @property
    def ply_count(self) -> int:
        """Current ply index (0 = initial position, 1 = after white's first move)."""
        return self._ply_count

    @property
    def game_tree(self):
        """The loaded/built game tree, or None."""
        return self._game_tree

    def get_hint(self) -> None:
        """Ask the engine for the best move + principal variation (M9).

        Ignored when it is not the player's turn, the game is over, or AI
        is already thinking.  Uses depth=6 for a richer PV; the first
        ply alone would be ~4-deep. Emits hint_ready(squares, message):
        ``squares`` = [from_sq, to_sq] of the recommended move for
        board highlighting; ``message`` shows the full PV (up to 4 moves
        ahead) with the final eval in pawns.

        The message is decorated with a short textual qualifier when the
        recommended move is tactically notable — ``(N взятий)`` for a
        multi-capture, ``(в дамки!)`` for a promoting pawn advance.
        These are cheap-to-compute, unambiguous hints; subjective labels
        like "жертва" are avoided because reliable detection would need
        a multi-ply tactical re-search.
        """
        if self._current_turn != self._player_color:
            return
        if self._ai_thread is not None:
            return
        try:
            from draughts.game.analysis import compute_pv, get_ai_analysis
            from draughts.game.headless import HeadlessGame

            hg = HeadlessGame(position=self.board.to_position_string(), auto_ai=False)
            hg._turn = self._current_turn

            # Full analysis for the recommended move and its eval.
            analysis = get_ai_analysis(hg, depth=6)
            if analysis.best_move is None:
                return
            best = analysis.best_move
            from_sq = best.path[0]
            to_sq = best.path[-1]
            score = analysis.score
            score_str = f"{score:+.1f}"
            qualifier = self._hint_qualifier(best)

            # Principal variation (up to 4 moves). Starts with ``best``;
            # we re-run it to keep a single, consistent code path in
            # compute_pv (including board-state mutations).
            pv = compute_pv(hg, depth=6, pv_length=4)
            pv_notations = [self._format_move_notation(mv) for mv in pv]
            if pv_notations:
                pv_text = " ".join(pv_notations)
                message = f"Лучший ход: {pv_text} (оценка: {score_str})"
            else:
                # Fallback: should not happen because analysis.best_move
                # was non-None, but guard just in case.
                from_note = self.board.pos_to_notation(*from_sq)
                to_note = self.board.pos_to_notation(*to_sq)
                sep = ":" if best.kind == "capture" else "-"
                message = f"Лучший ход: {from_note}{sep}{to_note} (оценка: {score_str})"

            if qualifier:
                message = f"{message} [{qualifier}]"

            self.hint_ready.emit([from_sq, to_sq], message)
        except Exception:
            logger.exception("get_hint failed")

    def _hint_qualifier(self, mv) -> str:
        """Return a short tactical label for ``mv`` (or empty string).

        * Multi-capture (≥2 pieces taken) → ``N взятий`` (plural rule RU).
        * Promotion (pawn advance landing on last rank) → ``в дамки!``
        * Otherwise → ``""`` so the hint does not gain noise on quiet moves.

        Pure: reads only ``self.board`` and the move; no engine call, no
        board mutation, O(len(path)).
        """
        if mv.kind == "capture" and len(mv.path) >= 3:
            # len(path) = N+1 where N is the number of captures.
            n_caps = len(mv.path) - 1
            if n_caps >= 5:
                word = "взятий"
            elif n_caps in (2, 3, 4):
                word = "взятия"
            else:
                word = "взятие"
            return f"{n_caps} {word}"

        # Promotion: a non-king piece whose final square is the promote row.
        # White promotes on row 0 (top), black on row BOARD_SIZE-1 (bottom).
        from draughts.config import BOARD_SIZE

        x0, y0 = mv.path[0]
        piece = self.board.piece_at(x0, y0)
        if piece and not Board.is_king(piece):
            _xf, yf = mv.path[-1]
            promote_row = 0 if Board.is_white(piece) else BOARD_SIZE - 1
            if yf == promote_row:
                return "в дамки!"

        return ""

    @staticmethod
    def _format_move_notation(mv) -> str:
        """Render an AIMove as readable algebraic notation (e.g. 'c3-d4', 'e5:c3:a5')."""
        sep = ":" if mv.kind == "capture" else "-"
        squares = [Board.pos_to_notation(x, y) for x, y in mv.path]
        if mv.kind == "capture":
            return sep.join(squares)
        return f"{squares[0]}{sep}{squares[-1]}"

    def get_book_moves(self) -> list[tuple[str, int, tuple[tuple[int, int], tuple[int, int]]]]:
        """Return opening-book moves for the current position (M9.b).

        Each entry is (notation, weight, (from_sq, to_sq)) where notation
        is like 'c3-d4' / 'e5:c3:a5', weight is the raw book weight
        (typically #games this move was played in our training set), and
        (from_sq, to_sq) are the internal (x, y) tuples of the first and
        last squares of the path for UI highlighting.

        Empty list if the position is not in the book, or the book is
        disabled, or no book is loaded.
        """
        if not self.settings.use_opening_book:
            return []
        from draughts.game.ai import DEFAULT_BOOK

        if DEFAULT_BOOK is None:
            return []
        moves_and_weights = DEFAULT_BOOK.probe_all(self.board, self._current_turn)
        result: list[tuple[str, int, tuple[tuple[int, int], tuple[int, int]]]] = []
        for ai_move, weight in moves_and_weights:
            notation = self._format_move_notation(ai_move)
            fx, fy = ai_move.path[0]
            tx, ty = ai_move.path[-1]
            from_sq: tuple[int, int] = (int(fx), int(fy))
            to_sq: tuple[int, int] = (int(tx), int(ty))
            result.append((notation, weight, (from_sq, to_sq)))
        return result

    def request_analysis(self, depth: int = 6) -> object:  # returns Analysis | None
        """Analyze the current position synchronously and return an Analysis.

        Delegates to draughts.game.analysis.get_ai_analysis() via a temporary
        HeadlessGame wrapper so the analysis uses an isolated SearchContext.
        This method is intended for use by the AnalysisPane which calls it
        in its own background QThread, so it must NOT be called from the
        main thread when a long-running analysis is acceptable.

        Returns None if the position cannot be analyzed (no board available).
        """
        try:
            from draughts.game.analysis import get_ai_analysis
            from draughts.game.headless import HeadlessGame

            hg = HeadlessGame(
                position=self.board.to_position_string(),
                auto_ai=False,
            )
            # Override the turn to match the current game state
            hg._turn = self._current_turn
            return get_ai_analysis(hg, depth=depth)
        except Exception:
            logger.exception("request_analysis failed")
            return None
