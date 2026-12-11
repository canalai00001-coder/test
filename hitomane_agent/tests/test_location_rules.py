import unittest
from datetime import date

from hitomane_agent import location_rules as lr

HEAD = lr.HEAD
LOCS = [("北海道", "札幌市"), ("青森県", "八戸市"), ("東京都", "新宿区"), ("京都府", "京都市"),
        ("愛知県", "名古屋市"), ("広島県", "廿日市市"), ("広島県", "広島市")]


def rules(*rows):
    r, bad = lr.parse([HEAD] + [list(x) for x in rows])
    return r


class TestLocationRules(unittest.TestCase):
    def test_exclude(self):
        rs = rules(["", "ArK", "", "作らない", "北海道、青森、広島県廿日市市"])
        out, notes = lr.apply(rs, LOCS, "ArK株式会社", "通勤", date(2026, 12, 11))
        self.assertEqual(out, [("東京都", "新宿区"), ("京都府", "京都市"), ("愛知県", "名古屋市"), ("広島県", "広島市")])
        self.assertIn("3か所", notes[0])

    def test_kyoto_is_not_tokyo(self):
        out, _ = lr.apply(rules(["", "ArK", "", "作らない", "京都"]), LOCS, "ArK", "通勤", date(2026, 12, 11))
        self.assertIn(("東京都", "新宿区"), out)
        self.assertNotIn(("京都府", "京都市"), out)

    def test_only_then_exclude(self):
        rs = rules(["", "ArK", "", "この勤務地だけ", "広島県、愛知県"], ["", "ArK", "", "作らない", "廿日市市"])
        out, _ = lr.apply(rs, LOCS, "ArK", "", date(2026, 12, 11))
        self.assertEqual(out, [("愛知県", "名古屋市"), ("広島県", "広島市")])

    def test_other_company_commute_tool_and_period(self):
        rs = rules(["", "ArK", "入寮", "作らない", "北海道"],
                   ["", "Bowery", "", "作らない", "東京都"],
                   ["", "ArK", "", "作らない", "愛知県", "2026/12/01", "2026/12/10"],
                   ["ヒトマネ", "ArK", "", "作らない", "青森県"])
        q = [r for r in rs if not r.tool or "q-mate" in r.tool.lower()]  # load と同じく、ツールで先に絞る
        self.assertEqual(len(q), 3)
        self.assertEqual(lr.apply(q, LOCS, "ArK株式会社", "通勤", date(2026, 12, 11)), (LOCS, []))
        self.assertEqual(len(lr.apply(q, LOCS, "ArK株式会社", "入寮", date(2026, 12, 11))[0]), 6)
        self.assertEqual(len(lr.apply(q, LOCS, "ArK株式会社", "通勤", date(2026, 12, 10))[0]), 6)  # 期間の最終日は含む
        self.assertEqual(len(lr.apply(rs, LOCS, "ArK株式会社", "通勤", date(2026, 12, 11))[0]), 6)  # ヒトマネなら青森も外れる

    def test_nothing_left_is_error(self):
        with self.assertRaises(ValueError):
            lr.apply(rules(["", "ArK", "", "この勤務地だけ", "沖縄県"]), LOCS, "ArK", "通勤", date(2026, 12, 11))

    def test_bad_rows_are_reported(self):
        r, bad = lr.parse([HEAD, ["", "ArK", "", "外す", "北海道"], ["", "ArK", "", "作らない", "北海道", "あした"], []])
        self.assertEqual(r, [])
        self.assertEqual(len(bad), 2)

    def test_disabled_without_setting(self):
        self.assertEqual(lr.load({"location_rules": {"spreadsheet_id": ""}}, "Q-mate"), [])


if __name__ == "__main__":
    unittest.main()


class TestHitomaneUsableLocations(unittest.TestCase):
    def test_rules_applied_after_ng(self):
        from hitomane_agent import generator as g
        bank = g.Bank()
        bank.locations = [{"pref": p, "city": c} for p, c in LOCS]
        bank.ng_by_company = {"ArK": ["沖縄県", "東京都"]}
        bank.location_rules = rules(["", "ArK", "", "作らない", "北海道、青森"])
        got = [(x["pref"], x["city"]) for x in g.usable_locations(bank, "ArK株式会社", "通勤")]
        self.assertEqual(got, [("京都府", "京都市"), ("愛知県", "名古屋市"), ("広島県", "廿日市市"), ("広島県", "広島市")])
        bank.location_rules = rules(["", "ArK", "", "この勤務地だけ", "沖縄県"])
        with self.assertRaises(g.GenerateError):
            g.usable_locations(bank, "ArK", "通勤")
