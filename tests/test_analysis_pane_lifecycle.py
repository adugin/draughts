"""F3 book rendering, cancellation and stale Qt signal regressions."""

from threading import Event
from time import monotonic

import pytest
from draughts.app.controller import GameController
from draughts.config import Color
from draughts.game.ai import AIMove
from draughts.game.analysis import Analysis
from draughts.game.board import Board
from draughts.ui.analysis_pane import AnalysisWorker
from draughts.ui.main_window import MainWindow
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="module", autouse=True)
def app():
    yield QApplication.instance() or QApplication([])


def _wait_for(predicate):
    deadline = monotonic() + 5
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.fixture
def window(app, monkeypatch):
    class Book:
        @staticmethod
        def probe_all(board, color):
            return [(AIMove("move", [(2, 5), (3, 4)]), 12)]

    monkeypatch.setattr("draughts.game.ai.DEFAULT_BOOK", Book())
    controller = GameController()
    w = MainWindow(controller)
    w.show()
    controller.new_game()
    app.processEvents()
    yield w
    w.close()
    _wait_for(lambda: not w._analysis_pane._jobs)


@pytest.mark.parametrize("interrupt", ["stop", "menu", "close", "position"])
def test_opening_book_and_late_result_after_restart(window, monkeypatch, interrupt):
    # First run returns a valid result even after cancel. The replacement
    # must remain active and be the only one allowed to update the pane.
    started, release_first, release_second = Event(), Event(), Event()

    def delayed(worker):
        first = not started.is_set()
        started.set()
        (release_first if first else release_second).wait(5)
        worker.finished.emit(Analysis(None, 11 if first else 42, 0, 4, 7))

    monkeypatch.setattr(AnalysisWorker, "run", delayed)
    pane = window._analysis_pane
    results = []
    pane.analysis_done.connect(results.append)
    original_size = window.size()
    window._act_toggle_pane.trigger()
    assert pane._book_val.text() == "c3-d4 (12)"
    pane._btn_run.click()
    try:
        _wait_for(started.is_set)
        first = pane._worker
        if interrupt == "stop":
            pane._btn_stop.click()
            assert pane._status_lbl.text() == "Остановлено"
        elif interrupt == "position":
            window._controller.new_game()
        else:
            if interrupt == "menu":
                window._act_toggle_pane.trigger()
            else:
                pane.close()
            assert not window._act_toggle_pane.isChecked()
            assert not pane.isVisible()
            assert window.size() == original_size
            window._act_toggle_pane.trigger()

        assert first._cancelled
        assert not pane.is_running
        assert pane._btn_run.isVisible() and pane._btn_run.isEnabled()
        assert not pane._btn_stop.isEnabled()
        pane._btn_run.click()
        release_first.set()
        _wait_for(lambda: first not in pane._jobs)
        assert pane.is_running
        assert not results
        assert pane._score_val.text() == "…"
        release_second.set()
        _wait_for(lambda: not pane.is_running)
        assert [r.score for r in results] == [42]
        assert pane._score_val.text() == "+42"
        assert pane._btn_run.isEnabled()
        pane.set_position(Board(), Color.BLACK)
        assert pane._score_val.text() == "—"
    finally:
        release_first.set()
        release_second.set()


def test_stop_rejects_already_queued_result(window, monkeypatch):
    emitted = Event()

    def immediate(worker):
        worker.finished.emit(Analysis(None, 12, 0, 4, 7))
        emitted.set()

    monkeypatch.setattr(AnalysisWorker, "run", immediate)
    window._act_toggle_pane.trigger()
    pane = window._analysis_pane
    results = []
    pane.analysis_done.connect(results.append)
    pane._btn_run.click()
    assert emitted.wait(5)  # do not pump the GUI queue until Stop
    pane._btn_stop.click()
    _wait_for(lambda: not pane._jobs)
    assert not results
    assert pane._status_lbl.text() == "Остановлено"


def test_search_and_continuation_share_deadline(monkeypatch):
    deadlines = []

    def search(board, color, depth, *, deadline, ctx):
        deadlines.append(deadline)
        return AIMove("move", [(2, 5), (3, 4)])

    def continuation(game, *, depth, pv_length, deadline):
        deadlines.append(deadline)
        return []

    monkeypatch.setattr("draughts.game.ai._search_best_move", search)
    monkeypatch.setattr("draughts.game.analysis.compute_pv", continuation)
    worker = AnalysisWorker(Board(), Color.WHITE, time_ms=3000)
    worker.run()
    assert len(deadlines) == 2 and deadlines[0] == deadlines[1]
