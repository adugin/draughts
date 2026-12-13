"""Analysis pane — dockable widget for live engine analysis (D12 / ROADMAP #15).

Shows the engine thinking about the current position in a background thread.
Toggle with F3 from the main window.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from draughts.config import Color
    from draughts.game.ai import AIMove
    from draughts.game.analysis import Analysis

from draughts.game.board import Board
from draughts.ui.theme_engine import get_theme_colors as _get_theme_colors

logger = logging.getLogger("draughts.analysis_pane")


def _format_move(move: AIMove) -> str:
    separator = ":" if move.kind == "capture" else "-"
    return separator.join(Board.pos_to_notation(*square) for square in move.path)


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


class AnalysisWorker(QObject):
    """Runs engine analysis in a background thread.

    Emits ``finished`` with an ``Analysis`` result when done,
    or ``None`` if analysis could not complete.
    """

    finished = pyqtSignal(object)  # Analysis | None

    def __init__(self, board: Board, color: Color, time_ms: int = 3000):
        super().__init__()
        from draughts.game.ai.state import SearchContext

        self._board = board
        self._color = color
        self._time_ms = time_ms
        self._cancelled = False
        # Created in the caller's thread so cancel() can reach the
        # search's cooperative deadline while run() executes.
        self._ctx = SearchContext()

    def cancel(self) -> None:
        """Request cooperative cancellation (callable from any thread).

        Moves the search deadline into the past — the deadline check in
        _alphabeta raises SearchCancelledError within milliseconds (same
        pattern as engine.session._cmd_stop). QThread.quit() alone cannot
        interrupt a slot that is already executing (audit #7 BUG-2).
        """
        self._cancelled = True
        self._ctx.deadline = time.perf_counter() - 1.0

    def run(self) -> None:
        try:
            # Build an Analysis-like result using a single depth-limited search.
            # Previously this ran find_move_timed AND _search_best_move, doing
            # the work twice and discarding the first result (BUG-006).
            from draughts.game.ai import _generate_all_moves, _search_best_move, adaptive_depth, evaluate_position
            from draughts.game.analysis import Analysis, compute_pv
            from draughts.game.headless import HeadlessGame

            if self._cancelled:
                self.finished.emit(None)
                return

            t0 = time.perf_counter()
            moves = _generate_all_moves(self._board, self._color)
            effective_depth = adaptive_depth(6, self._board)
            static = evaluate_position(self._board.grid, self._color)

            # Search and PV share a single wall-clock budget.
            deadline = t0 + self._time_ms / 1000.0
            if self._cancelled:
                self.finished.emit(None)
                return
            best = _search_best_move(self._board, self._color, effective_depth, deadline=deadline, ctx=self._ctx)
            search_score = self._ctx.last_score if best is not None else static

            result = Analysis(
                best_move=best,
                score=search_score,
                static_score=static,
                depth=effective_depth,
                legal_move_count=len(moves),
            )
            # Compute principal variation (M9.c) — fresh HeadlessGame with
            # a copy of the current board avoids mutating self._board.
            pv: list = []
            if best is not None and not self._cancelled and time.perf_counter() < deadline:
                try:
                    hg = HeadlessGame(position=self._board.to_position_string(), auto_ai=False)
                    hg._turn = self._color
                    pv = compute_pv(
                        hg,
                        depth=effective_depth,
                        pv_length=5,
                        deadline=deadline,
                    )
                except Exception:
                    logger.exception("compute_pv failed in AnalysisWorker")
            result._elapsed_ms = (time.perf_counter() - t0) * 1000.0  # type: ignore[attr-defined]
            result._pv = pv  # type: ignore[attr-defined]
        except Exception:
            logger.exception("AnalysisWorker crashed")
            result = None
        self.finished.emit(None if self._cancelled else result)


# ---------------------------------------------------------------------------
# Analysis pane widget
# ---------------------------------------------------------------------------


class AnalysisPane(QDockWidget):
    """Side pane that displays engine analysis of the current position.

    Dockable to the right side of the main window. Toggle with F3.
    Auto-updates when the board position changes (unless the game engine
    is already thinking).
    """

    #: Emitted when the pane finishes an analysis pass
    analysis_done = pyqtSignal(object)  # Analysis | None

    def __init__(self, parent=None):
        super().__init__("Анализ позиции", parent)
        # Resolve theme from parent window or default
        current_theme = "dark_wood"
        if parent is not None and hasattr(parent, "_current_theme"):
            current_theme = parent._current_theme
        self._tc = _get_theme_colors(current_theme)
        self.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )

        # Keep cancelled senders alive until the queued finish slot can release them.
        self._jobs: set[AnalysisWorker] = set()
        self._worker: AnalysisWorker | None = None
        self._current_board = None
        self._current_color = None

        self._build_ui()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        tc = self._tc
        _label_style = f"color: {tc['fg']}; font-size: 12px;"
        _value_style = f"color: {tc['fg_accent']}; font-size: 12px; font-weight: bold;"
        _caption_style = f"color: {tc['caption_fg']}; font-size: 11px;"

        container = QWidget()
        container.setStyleSheet(f"background-color: {tc['bg']};")
        self.setWidget(container)

        outer = QVBoxLayout(container)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        # --- Score row ---
        score_row = QHBoxLayout()
        score_lbl = QLabel("Оценка:")
        score_lbl.setStyleSheet(_label_style)
        score_row.addWidget(score_lbl)
        self._score_val = QLabel("—")
        self._score_val.setStyleSheet(_value_style)
        bold = QFont()
        bold.setBold(True)
        bold.setPointSize(14)
        self._score_val.setFont(bold)
        score_row.addWidget(self._score_val)
        score_row.addStretch()
        outer.addLayout(score_row)

        # --- Best move row ---
        bm_row = QHBoxLayout()
        bm_lbl = QLabel("Лучший ход:")
        bm_lbl.setStyleSheet(_label_style)
        bm_row.addWidget(bm_lbl)
        self._bm_val = QLabel("—")
        self._bm_val.setStyleSheet(_value_style)
        bm_row.addWidget(self._bm_val)
        bm_row.addStretch()
        outer.addLayout(bm_row)

        # --- Principal variation row (M9.c) ---
        pv_row = QHBoxLayout()
        pv_lbl = QLabel("Продолжение:")
        pv_lbl.setStyleSheet(_label_style)
        pv_row.addWidget(pv_lbl)
        self._pv_val = QLabel("—")
        self._pv_val.setStyleSheet(_value_style)
        self._pv_val.setWordWrap(True)
        self._pv_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pv_row.addWidget(self._pv_val, 1)
        outer.addLayout(pv_row)

        # --- Depth row ---
        depth_row = QHBoxLayout()
        depth_lbl = QLabel("Глубина:")
        depth_lbl.setStyleSheet(_label_style)
        depth_row.addWidget(depth_lbl)
        self._depth_val = QLabel("—")
        self._depth_val.setStyleSheet(_value_style)
        depth_row.addWidget(self._depth_val)
        depth_row.addStretch()
        outer.addLayout(depth_row)

        # --- Time row ---
        time_row = QHBoxLayout()
        time_lbl = QLabel("Время:")
        time_lbl.setStyleSheet(_label_style)
        time_row.addWidget(time_lbl)
        self._time_val = QLabel("—")
        self._time_val.setStyleSheet(_value_style)
        time_row.addWidget(self._time_val)
        time_row.addStretch()
        outer.addLayout(time_row)

        # --- Legal moves row ---
        lm_row = QHBoxLayout()
        lm_lbl = QLabel("Ходов:")
        lm_lbl.setStyleSheet(_label_style)
        lm_row.addWidget(lm_lbl)
        self._lm_val = QLabel("—")
        self._lm_val.setStyleSheet(_value_style)
        lm_row.addWidget(self._lm_val)
        lm_row.addStretch()
        outer.addLayout(lm_row)

        # --- Opening book row (M9.b) ---
        book_row = QHBoxLayout()
        book_lbl = QLabel("Дебют:")
        book_lbl.setStyleSheet(_label_style)
        book_row.addWidget(book_lbl)
        self._book_val = QLabel("—")
        self._book_val.setStyleSheet(_value_style)
        self._book_val.setWordWrap(True)
        self._book_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        book_row.addWidget(self._book_val, 1)
        outer.addLayout(book_row)

        # --- Status label ---
        self._status_lbl = QLabel("Нажмите «Анализ» для запуска")
        self._status_lbl.setStyleSheet(_caption_style)
        self._status_lbl.setWordWrap(True)
        outer.addWidget(self._status_lbl)

        outer.addStretch()

        # --- Buttons ---
        btn_row = QHBoxLayout()
        self._btn_run = QPushButton("Анализ")
        self._btn_run.clicked.connect(self._start_analysis)
        btn_row.addWidget(self._btn_run)

        self._btn_stop = QPushButton("Стоп")
        self._btn_stop.setEnabled(False)
        self._btn_stop.clicked.connect(self.stop_analysis)
        btn_row.addWidget(self._btn_stop)
        outer.addLayout(btn_row)

        container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def refresh_theme(self, theme_name: str) -> None:
        """Re-resolve theme colors and re-apply inline styles."""
        self._tc = _get_theme_colors(theme_name)
        tc = self._tc
        _label_style = f"color: {tc['fg']}; font-size: 12px;"
        _value_style = f"color: {tc['fg_accent']}; font-size: 12px; font-weight: bold;"
        _caption_style = f"color: {tc['caption_fg']}; font-size: 11px;"

        # Container background
        container = self.widget()
        if container is not None:
            container.setStyleSheet(f"background-color: {tc['bg']};")

        # Labels
        for w in (
            self._score_val,
            self._bm_val,
            self._pv_val,
            self._depth_val,
            self._time_val,
            self._lm_val,
            self._book_val,
        ):
            w.setStyleSheet(_value_style)
        self._status_lbl.setStyleSheet(_caption_style)
        # Find all QLabel children that are row labels (not value labels)
        for child in self.findChildren(QLabel):
            if child not in (
                self._score_val,
                self._bm_val,
                self._pv_val,
                self._depth_val,
                self._time_val,
                self._lm_val,
                self._book_val,
                self._status_lbl,
            ):
                child.setStyleSheet(_label_style)

    def set_position(self, board: Board, color: Color) -> None:
        """Update the position that will be analyzed on the next run."""
        self.stop_analysis()
        self._current_board = board.copy()
        self._current_color = color
        self._reset_results("—")
        self._status_lbl.setText("Нажмите «Анализ» для запуска")
        self._refresh_book_row(board, color)

    def _reset_results(self, placeholder: str) -> None:
        for label in (self._score_val, self._bm_val, self._pv_val, self._depth_val, self._time_val, self._lm_val):
            label.setText(placeholder)

    def _refresh_book_row(self, board: Board, color: Color) -> None:
        """Query the opening book and populate the 'Дебют' row (M9.b).

        Shows up to 5 top moves by weight inline; the full list is put
        into the tooltip so crowded openings stay readable.
        """
        try:
            from draughts.game.ai import DEFAULT_BOOK
        except Exception:
            self._book_val.setText("—")
            self._book_val.setToolTip("")
            return

        if DEFAULT_BOOK is None:
            self._book_val.setText("—")
            self._book_val.setToolTip("Книга не загружена")
            return

        moves = DEFAULT_BOOK.probe_all(board, color)
        if not moves:
            self._book_val.setText("вне книги")
            self._book_val.setToolTip("")
            return

        def fmt(mv_weight: tuple) -> str:
            mv, w = mv_weight
            return f"{_format_move(mv)} ({w})"

        top = ", ".join(fmt(m) for m in moves[:5])
        extra = "" if len(moves) <= 5 else f" (+{len(moves) - 5})"
        self._book_val.setText(top + extra)
        self._book_val.setToolTip("\n".join(fmt(m) for m in moves))

    def request_analysis(self, board: Board | None = None, color: Color | None = None) -> None:
        """Start analysis, optionally updating position first."""
        if board is not None or color is not None:
            board = board if board is not None else self._current_board
            color = color if color is not None else self._current_color
            if board is not None and color is not None:
                self.set_position(board, color)
        self._start_analysis()

    def stop_analysis(self) -> None:
        """Invalidate a job before cancelling it. A result may already be queued."""
        if self._worker is None:
            return
        worker = self._worker
        self._set_worker(None)
        worker.cancel()
        self._reset_results("—")
        self._status_lbl.setText("Остановлено")

    def _set_worker(self, worker: AnalysisWorker | None) -> None:
        self._worker = worker
        self._btn_run.setEnabled(worker is None)
        self._btn_stop.setEnabled(worker is not None)

    @property
    def is_running(self) -> bool:
        return self._worker is not None

    @pyqtSlot(object)
    def _on_analysis_finished(self, result: Analysis | None) -> None:
        worker = self.sender()
        if not isinstance(worker, AnalysisWorker):
            return
        self._jobs.discard(worker)
        if worker is not self._worker:
            return
        self._set_worker(None)

        if result is None:
            self._status_lbl.setText("Ошибка анализа")
            return

        # Update labels
        score = result.score
        if abs(score) >= 900:
            score_text = "Выигрыш" if score > 0 else "Проигрыш"
        else:
            sign = "+" if score >= 0 else ""
            score_text = f"{sign}{score:.0f}"
        self._score_val.setText(score_text)

        self._bm_val.setText(_format_move(result.best_move) if result.best_move is not None else "нет ходов")

        self._depth_val.setText(str(result.depth))
        self._lm_val.setText(str(result.legal_move_count))

        elapsed_ms = getattr(result, "_elapsed_ms", None)
        if elapsed_ms is not None:
            self._time_val.setText(f"{elapsed_ms / 1000.0:.2f} с")
        else:
            self._time_val.setText("—")

        # Principal variation (M9.c)
        pv = getattr(result, "_pv", None) or []
        self._pv_val.setText(" ".join(_format_move(m) for m in pv) or "—")

        self._status_lbl.setText("Готово")
        self.analysis_done.emit(result)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _start_analysis(self) -> None:
        if self._current_board is None or self._current_color is None:
            self._status_lbl.setText("Позиция не задана")
            return
        if self.is_running:
            return
        pool = QThreadPool.globalInstance()
        if pool is None:
            self._status_lbl.setText("Анализ недоступен")
            return

        worker = AnalysisWorker(self._current_board.copy(), self._current_color, time_ms=3000)
        self._jobs.add(worker)
        self._set_worker(worker)
        self._status_lbl.setText("Анализирую…")
        self._reset_results("…")
        # The pool owns the executing thread. Stopping or replacing a
        # position never waits for it or deletes a running QThread.
        # Qt queues the signal from the pool to the pane's GUI-thread slot.
        worker.finished.connect(self._on_analysis_finished)
        pool.start(worker.run)
