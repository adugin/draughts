"""Live theme preview, cancellation and rendering in child windows."""

import pytest
from draughts.app.controller import GameController
from draughts.ui.dialogs import OptionsDialog
from draughts.ui.main_window import MainWindow
from draughts.ui.playback import PlaybackDialog
from draughts.ui.puzzle_widget import PuzzleTrainer
from draughts.ui.theme_engine import get_board_style
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication


@pytest.mark.parametrize("accept", [False, True])
@pytest.mark.parametrize(("initial", "preview"), [("dark_wood", "classic_light"), ("classic_light", "dark_wood")])
def test_preview_then_reopen_child_boards(monkeypatch, tmp_path, initial, preview, accept):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr("draughts.config.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr("draughts.ui.puzzle_widget._PROGRESS_PATH", tmp_path / "progress.json")
    c = GameController()
    c.settings.board_theme = initial
    w = MainWindow(c)
    w.show()
    seen = []

    def choose():
        dlg = app.activeModalWidget()
        if isinstance(dlg, OptionsDialog):
            combo = dlg._board_theme
            combo.setCurrentIndex(combo.findData(preview))
            seen.append((w._current_theme, w.board_widget._theme, c.settings.board_theme))
            if accept:
                dlg.accept()
            else:
                dlg.reject()
        elif dlg is not None:
            dlg.close()

    try:
        QTimer.singleShot(0, choose)
        w._on_options()
        assert seen == [(preview, preview, initial)]
        expected = preview if accept else initial
        assert c.settings.board_theme == w._current_theme == w.board_widget._theme == expected
        assert (tmp_path / "settings.json").exists() == accept
        for child in (PlaybackDialog(c.replay_history, w), PuzzleTrainer(w)):
            try:
                child.show()
                app.processEvents()
                assert child._board_widget._theme == expected
                assert child._board_widget._textures.theme == get_board_style(expected)
                assert child._board_widget.size() == w.board_widget.size()
            finally:
                child.close()
    finally:
        w.close()
