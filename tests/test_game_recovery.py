"""End-to-end regressions for branching, importing and resuming a game."""

from collections import Counter
from threading import Event

import pytest
from draughts.app.controller import AIWorker, GameController
from draughts.config import AUTOSAVE_FILENAME, Color
from draughts.game.ai import AIMove
from draughts.game.board import Board
from draughts.game.fen import START_FEN, board_to_fen, parse_fen
from draughts.game.pdn import PDNGame, load_pdn_file, parse_pdn
from draughts.game.replay import apply_pdn_move
from draughts.game.save import load_game
from draughts.ui.main_window import MainWindow
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="module", autouse=True)
def app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setattr("draughts.app.controller.get_data_dir", lambda: tmp_path)


@pytest.fixture
def controller(monkeypatch):
    monkeypatch.setattr(GameController, "_start_computer_turn", lambda self: None)
    return GameController()


@pytest.mark.parametrize("manual", [True, False])
def test_black_first_resume_with_custom_settings(controller, tmp_path, manual):
    controller.settings.invert_color = True
    controller.settings.difficulty = 1
    controller.settings.search_depth = 16
    controller.settings.remind = False
    controller.settings.pause = 1.25
    controller.new_game_from_position(Board(), Color.BLACK)
    controller.on_cell_left_click(*Board.notation_to_pos("b6"))
    controller.on_cell_left_click(*Board.notation_to_pos("a5"))
    assert controller.ply_count == 1

    path = tmp_path / AUTOSAVE_FILENAME
    if manual:
        path = tmp_path / "manual.json"
        controller.save_current_game(str(path))
    restored = GameController()
    restored.open_game(str(path))
    assert restored.settings == controller.settings
    assert restored.player_color == Color.BLACK
    assert restored.current_turn == Color.WHITE
    assert restored.replay_history == controller.replay_history
    assert restored.board.to_position_string() == controller.board.to_position_string()
    restored.jump_to_ply(0)
    assert restored.current_turn == Color.BLACK


@pytest.mark.parametrize("engine", [False, True])
def test_branch_replaces_future_and_stale_annotations(controller, tmp_path, engine):
    [game] = parse_pdn('[Result "0-1"]\n\n1.c3-d4 {main} b6-a5 0-1')
    controller.load_pdn_game(game)
    original = controller.replay_history
    controller.jump_to_ply(0)
    assert controller._position_counts == {original[0]: 1}
    assert controller.replay_history == original
    path = tmp_path / "game.pdn"
    controller.save_game_as_pdn(str(path))
    [exported] = load_pdn_file(path)
    assert exported.result == "0-1"
    assert exported.moves == game.moves
    assert exported.tree.root.children[0].comment == "main"

    if engine:
        controller.flip_sides()
        controller._on_ai_finished(AIMove("move", [(0, 5), (1, 4)]), controller._ai_generation)
    else:
        controller.on_cell_left_click(0, 5)
        controller.on_cell_left_click(1, 4)
    assert controller.ply_count == 1
    expected = [original[0], controller.board.to_position_string()]
    assert expected[1] != original[1]
    assert controller.replay_history == expected
    assert controller._position_counts == Counter(expected)
    assert controller.game_tree is None
    assert load_game(tmp_path / AUTOSAVE_FILENAME).positions == expected
    controller.save_game_as_pdn(str(path))
    [exported] = load_pdn_file(path)
    assert exported.moves == ["21-17"]
    assert exported.result == "*"
    controller.load_pdn_game(exported, start_ai=False)
    assert controller.replay_history == expected


def test_jump_undo_and_resume_restore_draw_counters(controller, tmp_path):
    game = PDNGame(headers={"SetUp": "1", "FEN": "W:WK29,K30:BK1,K2"}, moves=["a1-b2", "b8-c7", "b2-a1", "c7-b8"])
    controller.load_pdn_game(game)
    assert (controller._quiet_plies, controller._kings_only_plies) == (4, 4)
    assert controller._compute_repeated_game_hashes()
    controller.jump_to_ply(1)
    assert (controller._quiet_plies, controller._kings_only_plies) == (1, 1)
    assert not controller._compute_repeated_game_hashes()
    controller.jump_to_ply(4)
    controller.undo_move()
    assert (controller._quiet_plies, controller._kings_only_plies) == (2, 2)
    restored = GameController()
    restored.open_game(str(tmp_path / AUTOSAVE_FILENAME))
    assert restored.ply_count == 2
    assert restored.replay_history == controller.replay_history
    assert (restored._quiet_plies, restored._kings_only_plies) == (2, 2)


@pytest.mark.parametrize("moves", [["9-13"], ["22-18", "9-32"], ["23-18", "9-13", "18-15", "5-9"], ["22x18"]])
def test_illegal_pdn_does_not_replace_active_game(controller, moves):
    controller.load_pdn_game(parse_pdn("1.c3-b4 *")[0])
    original = controller.replay_history
    generation = controller._ai_generation
    tree = controller.game_tree
    with pytest.raises(ValueError, match=f"полуход {len(moves)}"):
        controller.load_pdn_game(PDNGame(moves=moves))
    assert controller._ai_generation == generation
    assert controller.game_tree is tree
    assert controller.replay_history == original
    assert controller.board.to_position_string() == original[-1]


def test_invalid_json_does_not_replace_settings_or_board(controller, tmp_path):
    path = tmp_path / "broken.json"
    path.write_text('{"difficulty":6,"invert_color":true,"positions":["' + "b" * 31 + "?" + '"]}', encoding="utf8")
    controller.settings.difficulty = 2
    old = controller.board.to_position_string()
    with pytest.raises(ValueError):
        controller.open_game(str(path))
    assert controller.settings.difficulty == 2
    assert controller.player_color == Color.WHITE
    assert controller.board.to_position_string() == old


def test_closed_capture_by_clicks_and_algebraic_pdn(controller, tmp_path):
    board, turn = parse_fen("B:W10,11,18,19:B14")
    controller.settings.invert_color = True
    controller.new_game_from_position(board, turn)
    for square in ("c5", "e7", "g5", "e3", "c5"):
        controller.on_cell_left_click(*Board.notation_to_pos(square))
    assert controller.ply_count == 1
    assert board_to_fen(controller.board, controller.current_turn) == "W:W:B14"
    path = tmp_path / "closed.PDN"
    path.write_text('[SetUp "1"]\n[FEN "B:W10,11,18,19:B14"]\n\n1...c5:e7:g5:e3:c5 0-1', encoding="utf8")
    restored = GameController()
    restored.open_game(str(path))
    assert restored.replay_history == controller.replay_history


def test_abbreviated_capture_requires_unique_path():
    board, turn = parse_fen("B:W10,11,18,19:B14")
    with pytest.raises(ValueError, match="ambiguous"):
        apply_pdn_move(board, "14x14", turn)
    assert board_to_fen(board, turn) == "B:W10,11,18,19:B14"
    board, turn = parse_fen("W:W23:B9,18")
    apply_pdn_move(board, "23x5", turn)
    assert board_to_fen(board, turn.opponent) == "B:W5:B"


@pytest.mark.parametrize("black", [True, False])
def test_database_replacement_drops_queued_move_and_unlocks_widget(app, monkeypatch, black):
    released = Event()
    emitted = Event()

    def delayed(worker):
        released.wait(5)
        move = [(2, 5), (3, 4)] if black else [(1, 2), (0, 3)]
        worker.finished.emit(AIMove("move", move), worker._generation)
        emitted.set()

    monkeypatch.setattr(AIWorker, "run", delayed)
    c = GameController()
    c.settings.invert_color = black
    c.settings.board_theme = "dark_wood" if black else "classic_light"
    w = MainWindow(c)
    w.show()
    try:
        c.new_game()
        if not black:
            c.on_cell_left_click(2, 5)
            c.on_cell_left_click(3, 4)
        assert c.is_thinking
        assert not w.board_widget.isEnabled()
        assert not any(a.isEnabled() for a in (w._act_load, w._act_browse_db, w._act_new, w._act_editor))
        game = PDNGame(headers={"SetUp": "1", "FEN": "B" + START_FEN[1:]}, moves=["9-13", "23-18"])
        w._on_pdn_db_game_selected(game)
        assert not c.is_thinking
        assert w.board_widget.isEnabled() and w._act_browse_db.isEnabled()
        assert w.board_widget.inverted == black
        assert c.current_turn == Color.BLACK
        c.jump_to_ply(0)
        assert c.current_turn == Color.BLACK
        c.jump_to_ply(2)
        assert c.current_turn == Color.BLACK
        assert c._pending_ai
    finally:
        released.set()
        # Deliver the queued result directly after the worker has sent it.
        # A full event pump also renders unrelated windows and timers.
        sent = emitted.wait(5)
        app.sendPostedEvents(None, QEvent.Type.MetaCall)
        w.close()
    assert sent
    assert not c._pending_ai
    assert c.ply_count == 2
    assert c.board.to_position_string() == c.replay_history[2]


@pytest.mark.parametrize("black", [False, True])
def test_closed_capture_hover_shows_clickable_landings(controller, black):
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    controller.settings.invert_color = black
    w = MainWindow(controller)
    widget = w.board_widget
    try:
        fen = "B:W10,11,18,19:B14" if black else "W:W14:B10,11,18,19"
        board, turn = parse_fen(fen)
        controller.new_game_from_position(board, turn)
        _, size, bx, by = widget._metrics()
        center = widget._cell_rect(2, 3, size, bx, by).center()
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            center,
            QPointF(),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)
        assert set(widget._hover_legal_moves) == {(4, 1), (4, 5)}
        widget.hint_squares = [(2, 3)]
        widget.start_hint_pulse([(2, 3)])
        controller.new_game()
        assert widget._hover_legal_moves == []
        assert widget.hint_squares is None
        assert not widget._hint_timer.isActive()
    finally:
        w.close()


@pytest.mark.parametrize("header", ['[Result "1-0"]', ""])
def test_finished_pdn_does_not_start_engine_or_lose_result(tmp_path, monkeypatch, header):
    c = GameController()
    started = []
    monkeypatch.setattr(c, "_start_computer_turn", lambda: started.append(True))
    path = tmp_path / "final.pdn"
    path.write_text(header + "\n\n1. 22-18 {win} (1. 22-17 0-1) 1-0", encoding="utf8")
    c.open_game(str(path))
    assert not started
    c.save_game_as_pdn(str(path))
    [game] = load_pdn_file(path)
    assert game.result == "1-0"
    assert game.moves == ["22-18"]
    assert game.tree.root.children[0].comment == "win"
    c.load_pdn_game(parse_pdn("1. 22-18 *")[0])
    assert started == [True]


def test_pdn_failed_replace_leaves_old_file(controller, tmp_path, monkeypatch):
    from pathlib import Path

    path = tmp_path / "old.pdn"
    path.write_text("1. 23-18 *", encoding="utf8")

    def fail(_src, _dst):
        raise OSError("cannot replace")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="cannot replace"):
        controller.save_game_as_pdn(str(path))
    assert path.read_text(encoding="utf8") == "1. 23-18 *"
    assert list(tmp_path.iterdir()) == [path]


def test_cancel_editor_does_not_resume_database_game(monkeypatch):
    c = GameController()
    started = []
    monkeypatch.setattr(c, "_start_computer_turn", lambda: started.append(True))
    w = MainWindow(c)
    try:
        w._on_pdn_db_game_selected(parse_pdn("1. 22-18 {win} 1-0")[0])
        original = c.board.to_position_string()
        tree = c.game_tree
        assert c.current_turn == c.computer_color
        w.enter_editor_mode()
        assert not w._act_browse_db.isEnabled()
        w._editor_clear_board()
        w._on_tree_node_clicked(0)
        w._editor_cancel()
        assert w._act_browse_db.isEnabled()
        assert not started
        assert c.game_tree is tree
        assert c.ply_count == 1
        assert c.board.to_position_string() == original
    finally:
        w.close()
