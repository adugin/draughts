"""Qt state and fallback paths for an incomplete document or progress file."""

import pytest
from draughts.game.board import Board
from draughts.ui import puzzle_widget
from draughts.ui.board_widget import BoardWidget
from draughts.ui.dialogs import InfoDialog
from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


def test_non_object_progress_falls_back_to_clean_session(tmp_path, monkeypatch):
    progress = tmp_path / "progress.json"
    monkeypatch.setattr(puzzle_widget, "_PROGRESS_PATH", progress)
    defaults = puzzle_widget._load_progress()
    progress.write_text('["puzzle_001"]', encoding="utf-8")
    assert puzzle_widget._load_progress() == defaults
    assert progress.read_text(encoding="utf-8") == '["puzzle_001"]'


def test_coordinate_colors_are_reloaded_together_on_theme_change(app):
    widget = BoardWidget()
    widget.set_board(Board())
    widget.set_theme("dark_wood")
    widget.grab()
    original = widget._label_colors
    assert original is not None
    widget.set_theme("classic_light")
    widget.grab()
    assert widget._label_colors is not None
    assert all(old != new for old, new in zip(original, widget._label_colors, strict=True))


def test_help_stays_readable_if_document_is_unavailable(app, monkeypatch):
    dialog = InfoDialog()
    browser = dialog._text_browser
    browser.clear()
    monkeypatch.setattr(browser, "document", lambda: None)
    dialog._populate()
    assert "Редактор позиций" in browser.toPlainText()
