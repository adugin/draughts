"""Offline checks for the project's Codex profiles. Run with Python 3.12+."""

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / ".codex" / "agents"


class AgentProfiles(unittest.TestCase):
    def test_role_catalog(self):
        guidance = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        table = guidance.partition("| Агент |")[2].split("\n\n", 1)[0]
        documented = re.findall(r"^\| `([a-z0-9-]+)` \|", table, re.MULTILINE)
        self.assertTrue(documented, "Missing role table in AGENTS.md")
        self.assertCountEqual(documented, [path.stem for path in PROFILES.glob("*.toml")])

    def test_profiles(self):
        for path in PROFILES.glob("*.toml"):
            with self.subTest(profile=path.name):
                profile = tomllib.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(profile["name"], path.stem)
                for field in ("description", "developer_instructions"):
                    self.assertIsInstance(profile[field], str)
                    self.assertTrue(profile[field].strip(), field)
                # Project convention. Leave model selection to the session.
                self.assertFalse({"model", "model_reasoning_effort"} & profile.keys())
                instructions = profile["developer_instructions"]
                for skill in re.findall(r"\$(draughts-[\w-]+)", instructions):
                    source = ROOT / ".agents" / "skills" / skill / "SKILL.md"
                    self.assertIn(f"name: {skill}", source.read_text(encoding="utf-8").splitlines()[:5])
                for filename in re.findall(r"\b(?:draughts|tests|docs)/[\w./-]+\.(?:py|md)\b", instructions):
                    self.assertTrue((ROOT / filename).is_file(), filename)


if __name__ == "__main__":
    unittest.main()
