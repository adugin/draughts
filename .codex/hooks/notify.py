"""Optional per-checkout Windows sound when Codex requests permission."""

import sys
from pathlib import Path

if sys.platform == "win32" and (Path(__file__).resolve().parents[1] / "local" / "sound").is_file():
    import winsound

    winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS)
