"""Format only Python files named by this Codex patch, including rename destinations."""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def targets(patch: str, cwd: Path) -> list[str]:
    files = set()
    for line in patch.splitlines():
        match = re.match(r"^\*\*\* (?:(?:Add|Update) File|Move to): (.+\.py)$", line)
        if not match:
            continue
        path = (cwd / match[1]).resolve()
        if path.is_file() and any(path.is_relative_to(ROOT / folder) for folder in ("draughts", "tests")):
            files.add(path.relative_to(ROOT).as_posix())
    return sorted(files)


if __name__ == "__main__":
    event = json.load(sys.stdin.buffer)
    paths = targets(event["tool_input"]["command"], Path(event.get("cwd", ROOT)))
    if paths:
        for args in (["check", "--fix"], ["format"]):
            result = subprocess.run([sys.executable, "-m", "ruff", *args, *paths], cwd=ROOT, capture_output=True)  # noqa: S603 - fixed interpreter and approved modules, no shell
            if result.returncode:
                print((result.stdout + result.stderr).decode(errors="replace"), file=sys.stderr)
                sys.exit(2)
