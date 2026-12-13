"""Local regression tests for Codex events. No real git commands are executed."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pre_tool
import quality_check
import ruff_hook


def event(command: str, tool: str = "Bash") -> dict:
    return {"tool_name": tool, "tool_input": {"command": command}}


class HookTests(unittest.TestCase):
    def test_commit_checks(self):
        with patch.object(pre_tool, "check", return_value="failed check") as run:
            for command in (
                "git commit -m test",
                'git -C "my path" commit',
                "git status && git commit",
                "git add x\ngit commit",
            ):
                self.assertEqual(pre_tool.reason(event(command)), "failed check")
            self.assertEqual(run.call_count, 4)
            for command in ("git log", "git show --format=%s", "git status", "git commit-tree x"):
                self.assertFalse(pre_tool.reason(event(command)))
            self.assertEqual(run.call_count, 4)

    def test_protected_operations(self):
        for command in (
            "git push origin --force",
            "git reset --hard",
            "Get-Content .env",
            "git add config/key.pem",
            "printenv",
        ):
            self.assertTrue(pre_tool.reason(event(command)), command)
        self.assertTrue(pre_tool.reason(event("*** Update File: .env.local", "apply_patch")))
        self.assertFalse(pre_tool.reason(event("*** Update File: docs/setup.md\n+git reset --hard", "apply_patch")))

    def test_missing_analyzer_blocks_commit(self):
        with patch.object(quality_check.subprocess, "run", side_effect=FileNotFoundError("missing")):
            self.assertIn("bandit: missing", quality_check.check())

    def test_patch_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name in ("draughts/a.py", "tests/b.py", "docs/c.py", "tests/old.py"):
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.touch()
            command = "\n".join(
                (
                    "*** Begin Patch",
                    "*** Add File: a.py",
                    "*** Update File: removed.py",
                    "*** Move to: ../tests/b.py",
                    "*** Delete File: ../tests/old.py",
                    "*** Add File: ../docs/c.py",
                    f"*** Update File: {Path(__file__).resolve()}",
                    "*** End Patch",
                )
            )
            with patch.object(ruff_hook, "ROOT", root):
                self.assertEqual(ruff_hook.targets(command, root / "draughts"), ["draughts/a.py", "tests/b.py"])

    def test_hook_paths(self):
        config = json.loads((quality_check.ROOT / ".codex/hooks.json").read_text(encoding="utf-8"))
        for groups in config["hooks"].values():
            for group in groups:
                for hook in group["hooks"]:
                    for field in ("command", "commandWindows"):
                        path = hook[field].split(".codex/hooks/")[1].split(".py")[0] + ".py"
                        self.assertTrue(Path(__file__).with_name(path).is_file())


if __name__ == "__main__":
    unittest.main()
