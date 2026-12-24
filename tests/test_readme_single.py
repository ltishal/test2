"""Один README: заметки о выпусках — только в README.txt, не россыпью файлов.

С 2026-12-19 весь выпускной дневник сведён в корневой README.txt (39 разделов,
от 7.0.2 до 5.9.0). Тест стережёт правило: в корне нет README-alpha*,
README-FULL-PROJECT* и RELEASE-alpha*, а README.txt читается и содержит шапку,
правило ведения и оглавление. tools/agent/README.md — не выпускная заметка,
это документация подпапки агента, на неё ссылается workflow.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.txt"

BAR = "=" * 80
SECTION = re.compile(r"^={80}\n(.+)\n={80}$", re.M)


class ReadmeSingleFile(unittest.TestCase):
    def test_no_separate_release_notes(self):
        stray = sorted(p.name for p in ROOT.glob("README-alpha*"))
        stray += sorted(p.name for p in ROOT.glob("README-FULL-PROJECT*"))
        stray += sorted(p.name for p in ROOT.glob("RELEASE-alpha*"))
        self.assertEqual(stray, [], "заметки о выпусках — только в README.txt")

    def test_readme_exists_and_has_header(self):
        self.assertTrue(README.is_file())
        text = README.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("МИР — единый README"))
        self.assertIn("Правило ведения", text)
        self.assertIn("Оглавление", text)

    def test_all_release_sections_are_here(self):
        text = README.read_text(encoding="utf-8")
        heads = SECTION.findall(text)
        self.assertGreaterEqual(len(heads), 30)
        self.assertTrue(heads[0].startswith("Alpha 7.0.2"))
        self.assertTrue(heads[-1].startswith("Alpha 5.9.0"))

    def test_agent_readme_is_not_a_release_note(self):
        self.assertTrue((ROOT / "tools" / "agent" / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
