"""Contract between the Chinese investor skills, observation engine and UI."""

import re
import unittest
from collections import Counter
from pathlib import Path

from leek import model

KINDS = {"chase", "technical", "panic", "hesitant", "herd", "value"}
SYMBOLS = {"GOLD", "BTC", "3690.HK", "0100.HK", "PEPE", "MU", "QQQ", "AAPL", "KO"}


class InvestorSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.people = model.people()

    def test_distinct_cast_and_complete_directory_index(self):
        ids = [p["id"] for p in self.people]
        self.assertEqual(ids, [f"p{i:02d}" for i in range(1, 25)])
        root = Path(__file__).resolve().parents[1] / "skills" / "people"
        self.assertEqual(set(ids), {p.parent.name for p in root.glob("*/SKILL.md")})
        for field in ("name", "job", "style", "voice", "summary"):
            self.assertEqual(len({p[field] for p in self.people}), len(ids), field)
        self.assertEqual({p["plan"] for p in self.people}, {False, True})

    def test_profile_fields_and_position_limits(self):
        for p in self.people:
            with self.subTest(investor=p["id"]):
                for key in ("name", "job", "style", "voice", "summary"):
                    self.assertIsInstance(p[key], str)
                    self.assertTrue(p[key].strip())
                self.assertRegex(p["avatar"], r"^[一-鿿]$")
                self.assertIs(type(p["plan"]), bool)
                for key in ("age", "capital", "horizon", "minutes"):
                    self.assertIs(type(p[key]), int)
                    self.assertGreater(p[key], 0)
                self.assertTrue(5 <= p["minutes"] <= 4320)
                self.assertTrue(0.12 <= p["risk"] <= 1.0)
                for key in ("tools", "symbols"):
                    self.assertIsInstance(p[key], list)
                    self.assertTrue(p[key])
                    self.assertTrue(all(isinstance(s, str) and s.strip() for s in p[key]))
                    self.assertEqual(len(p[key]), len(set(p[key])))
                self.assertLessEqual(set(p["symbols"]), SYMBOLS)

    def test_each_market_has_a_mix_of_investors(self):
        self.assertEqual(set(model.ASSETS), SYMBOLS)
        kinds = [p["archetype"] for p in self.people]
        self.assertEqual(Counter(kinds), {k: 4 for k in KINDS})
        self.assertTrue(all(a != b for a, b in zip(kinds, kinds[1:])))
        for symbol in SYMBOLS:
            with self.subTest(symbol=symbol):
                mix = Counter(p["archetype"] for p in self.people if symbol in p["symbols"])
                self.assertGreaterEqual(sum(mix.values()), 12)
                for kind in KINDS:
                    self.assertGreaterEqual(mix[kind], 2, kind)

    def test_role_instructions_match_their_public_profiles(self):
        voices = set()
        for p in self.people:
            with self.subTest(investor=p["id"]):
                skill = model.skill(p["id"])
                header = re.match(r"^---\nname: (\S+)\ndescription: (.+)\n---\n", skill)
                self.assertIsNotNone(header)
                self.assertEqual(header[1], p["id"])
                self.assertIn(p["name"], header[2])
                self.assertGreaterEqual(len(re.findall(r"[一-鿿]", skill)), 1500)
                for field in ("name", "job", "style", "voice"):
                    self.assertIn(p[field], skill)
                for phrase in (
                    f"{p['minutes']} 分钟",
                    f"{p['horizon']} 天",
                    f"{p['risk']:.0%}",
                    f"{p['capital']:,} 美元",
                ):
                    self.assertIn(phrase, skill)
                self.assertIn("有事先写下" if p["plan"] else "没有固定交易计划", skill)
                self.assertEqual(
                    set(re.findall(r"^- \*\*([A-Z0-9.]+)\*\*", skill, re.MULTILINE)), set(p["symbols"])
                )
                for tool in p["tools"]:
                    self.assertIn(tool, skill)
                for phase in model.PHASES:
                    self.assertRegex(
                        skill, rf"(?m)^- \*\*[^*\n]*{re.escape(phase)}[^*\n]*\*\*\s*\S.{{10,}}$"
                    )
                lines = re.findall(r"^> (.+)$", skill, re.MULTILINE)
                self.assertGreaterEqual(len(lines), 4)
                for line in lines:
                    self.assertNotIn(line, voices)
                    voices.add(line)


if __name__ == "__main__":
    unittest.main()
