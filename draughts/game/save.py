"""Game save/load and session history for Russian draughts.

Original Pascal format used plain text .sav files.
This implementation uses JSON for better structure and extensibility.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO, cast

from draughts.config import CHAR_TO_INT, Color, migrate_difficulty

_SAVE_FORMAT = 2  # six difficulty levels, explicit starting side and search depth


@dataclass
class GameSave:
    """Represents a saved game state."""

    difficulty: int = 1  # 1-6 (was 1-3 in legacy saves)
    speed: int = 1  # 1-3
    remind: bool = True  # hint for mandatory captures
    sound_effect: bool = False
    pause: float = 0.75  # animation delay multiplier (0.0-5.0)
    invert_color: bool = False  # True = player was playing as black
    positions: list[str] = field(default_factory=list)  # history of 32-char board states
    replay_positions: list[str] = field(default_factory=list)  # same positions for playback
    start_color: Color = Color.WHITE
    search_depth: int = 0
    format_version: int = _SAVE_FORMAT

    def __post_init__(self) -> None:
        if type(self.format_version) is not int or self.format_version != _SAVE_FORMAT:
            raise ValueError(f"Unsupported format_version: {self.format_version!r}")
        self.start_color = Color(self.start_color)
        for name, value, low, high in (
            ("difficulty", self.difficulty, 1, 6),
            ("speed", self.speed, 1, 3),
            ("search_depth", self.search_depth, 0, 16),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be {low}-{high}, got {value!r}")
        for name in ("remind", "sound_effect", "invert_color"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        if type(self.pause) not in (int, float) or not 0.0 <= self.pause <= 5.0:
            raise ValueError(f"pause must be 0.0-5.0, got {self.pause}")
        for name, positions in (("positions", self.positions), ("replay_positions", self.replay_positions)):
            if not isinstance(positions, list):
                raise ValueError(f"{name} must be a list")
            for i, pos in enumerate(positions):
                if not isinstance(pos, str) or len(pos) != 32 or any(c not in CHAR_TO_INT for c in pos):
                    raise ValueError(f"{name}[{i}] must contain 32 valid board characters")


@contextmanager
def atomic_text_writer(filepath: Path) -> Iterator[TextIO]:
    """Replace only after a successful write and close on the same filesystem."""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=filepath.parent, delete_on_close=False) as temp:
        yield cast(TextIO, temp)
        temp.close()  # Windows requires a closed handle for replacement.
        Path(temp.name).replace(filepath)


def _write_json(filepath: Path, data: dict[str, object]) -> None:
    with atomic_text_writer(filepath) as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)


def save_game(filepath: str | Path, game_save: GameSave) -> None:
    """Save game state to a JSON file."""
    _write_json(Path(filepath), asdict(game_save))


def load_game(filepath: str | Path) -> GameSave:
    """Load game state from a JSON file.

    Raises:
        FileNotFoundError: if the file does not exist.
        json.JSONDecodeError: if the file is not valid JSON.
        ValueError: if the data fails validation.
    """
    filepath = Path(filepath)
    data = json.loads(filepath.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "positions" not in data:
        raise ValueError("Expected a saved game with positions")
    # Backward compatibility: old saves used "movie" key
    if "movie" in data and "replay_positions" not in data:
        data["replay_positions"] = data.pop("movie")
    try:
        game = GameSave(**data)
    except TypeError as exc:
        raise ValueError(f"Invalid game save: {exc}") from exc
    if "format_version" not in data:
        # Older files have no scale marker. Keep their historical mapping
        # but never remap a game already written with the six-level scale.
        game.difficulty = migrate_difficulty(game.difficulty)
    return game


def autosave(filepath: str | Path, game_save: GameSave) -> None:
    """Quick save for auto-recovery. Same format as save_game."""
    save_game(filepath, game_save)


def save_history(filepath: str | Path, last_filename: str, pause: float) -> None:
    """Save session info (replaces original draughts.his).

    Stores the last opened save filename and the pause setting
    so the game can resume where the player left off.
    """
    _write_json(Path(filepath), {"last_filename": last_filename, "pause": pause})


def load_history(filepath: str | Path) -> tuple[str, float]:
    """Load session info.

    Returns:
        (last_filename, pause) tuple.

    Raises:
        FileNotFoundError: if the file does not exist.
    """
    filepath = Path(filepath)
    data = json.loads(filepath.read_text(encoding="utf-8"))
    return data["last_filename"], data["pause"]
