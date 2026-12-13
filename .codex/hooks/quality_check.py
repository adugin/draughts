"""Run the blocking checks directly or from the Codex pre-tool hook."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKS = (
    ("ruff", "check", "draughts", "tests"),
    ("ruff", "format", "--check", "draughts", "tests"),
    ("mypy", "draughts/game", "draughts/engine"),
    ("bandit", "-r", "draughts", "-q", "-lll"),
    ("pytest", "tests", "-q", "--tb=short"),
)


def check() -> str:
    failures = []
    for args in CHECKS:
        try:
            result = subprocess.run(  # noqa: S603 - fixed interpreter and approved modules, no shell
                [sys.executable, "-m", *args],
                cwd=ROOT,
                # The bitbase smoke test alone allows 600 seconds.
                timeout=1500 if args[0] == "pytest" else 300,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONUTF8": "1"},
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            failures.append(f"{args[0]}: {exc}")
            continue
        label = " ".join(args)
        if result.returncode:
            failures.append(f"{label} (exit {result.returncode})\n{result.stdout[-3500:]}")
        elif __name__ == "__main__":
            print(f"OK {label}", flush=True)
            if args[0] == "pytest":
                print(result.stdout.strip().splitlines()[-1])
    return "\n".join(failures)


if __name__ == "__main__":
    errors = check()
    if errors:
        print(errors, file=sys.stderr)
        sys.exit(2)
