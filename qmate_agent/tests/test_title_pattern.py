"""タイトルパターン（Q-mate_タイトル編集）で求人ボックス用職種名を組み立てる。"""
import random
import unittest
from datetime import date

from qmate_agent import generator as g, title_pattern as tp
from qmate_agent.schedule import read_plan

# 土台の「タイトル(施策案)」の形（3行目の見出しは当てにならないので列で指定する）
SHEET_B = [["", "", "", "", "", "", "", "職種名"], [],
           ["", "スタンバイタイトル", "", "", "", "2000", "", "", "", "", "", "ペルソナ向け↓"],
           ["1", "＜ガッツリ稼ぐ＞", "", "1", "「", "20代・30代在籍", "」", "くるまの製造スタッフ", "／", "二交代・夜勤なし", "／", "新生活サポートあり", "／", "稼いで遊べる"],
           ["2", "＜かんたん系＞", "", "2", "「", "20代在籍", "」", "", "／", "二交代・夜勤なし", "／", "住み込みOK", "／", "稼いで遊べる"]]
SHEET_A = [[], [], ["", "", "職種名", "", "夜勤", "", "固定", "", "待遇", "", "ターゲット層"],
           ["1", "「", "くるま", "」", "二交代・夜勤なし", "／", "年間休日120日", "／", "日払いOK", "／", "20代在籍"],
           ["2", "「", "", "」", "二交代・夜勤なし", "／", "年間休日120日", "／", "寮費0円", "／", "30代在籍"],
           ["3", "「", "", "」", "二交代・夜勤なし", "／", "年間休日120日", "／", "社会保険完備", "／", "30代在籍"]]
TABLE = [tp.HEADERS] + tp.EXAMPLES


def pattern(name, values):
    p = tp.read_patterns(TABLE)[name]
    tp.load_pools(p, values)
    return p


def gen():
    return g.Generator(g.Bank(), [], rng=random.Random(3))


class TestRead(unittest.TestCase):
    def test_examples_are_valid(self):
        ps = tp.read_patterns(TABLE)
        self.assertEqual(list(ps), ["パターン1(今の形)", "パターン2(施策案)"])
        for p in ps.values():
            self.assertEqual(p.problems(), [])
        self.assertEqual(ps["パターン1(今の形)"].columns, {"固定": 6, "待遇": 8, "ターゲット層": 10})
        self.assertEqual((ps["パターン1(今の形)"].repeat, ps["パターン1(今の形)"].repeat_max), ("待遇", 3))

    def test_problems(self):
        p = tp.read_patterns([tp.HEADERS, ["x", "{ターゲット層}／{夜勤}", "シート", "待遇=I、だめ", "待遇×2"]])["x"]
        msg = "／".join(p.problems())
        self.assertIn("{職種名}", msg)
        self.assertIn("ターゲット層", msg)
        self.assertIn("だめ", msg)
        self.assertIn("くり返す部品「待遇」が型にありません", msg)

    def test_pools_use_numbered_rows_only(self):
        p = pattern("パターン2(施策案)", SHEET_B)
        self.assertEqual(p.pools["ターゲット層"], ["20代・30代在籍", "20代在籍"])
        self.assertEqual(p.pools["待遇"], ["新生活サポートあり", "住み込みOK"])
        self.assertEqual(p.pools["求人ボックスワード"], ["稼いで遊べる"])


class TestRender(unittest.TestCase):
    def test_empty_segment_and_brackets_are_removed(self):
        t = "「{ターゲット層}」{職種名}／{夜勤}／{待遇}／{求人ボックスワード}"
        self.assertEqual(tp.render(t, {"ターゲット層": "", "職種名": "検査", "夜勤": "二交代・夜勤なし",
                                       "待遇": ["寮", "日払い"], "求人ボックスワード": ""}),
                         "検査／二交代・夜勤なし／寮／日払い")


class TestPatternTitle(unittest.TestCase):
    def test_pattern2_shape(self):
        p = pattern("パターン2(施策案)", SHEET_B)
        t = gen().pattern_title(p, "くるまの製造スタッフ", "二交代・夜勤なし", "遠方からの応募可能")
        self.assertRegex(t, r"^「20代(・30代)?在籍」くるまの製造スタッフ／二交代・夜勤なし／(新生活サポートあり|住み込みOK)／遠方からの応募可能$")

    def test_box_word_falls_back_to_sheet_column(self):
        p = pattern("パターン2(施策案)", SHEET_B)
        self.assertTrue(gen().pattern_title(p, "検査", "二交代・夜勤なし", "").endswith("／稼いで遊べる"))

    def test_pattern1_matches_old_shape_and_repeats(self):
        p = pattern("パターン1(今の形)", SHEET_A)
        t = gen().pattern_title(p, "検査", "二交代・夜勤あり", "即日")
        self.assertRegex(t, r"^「検査」二交代・夜勤あり／年間休日120日／(日払いOK|寮費0円|社会保険完備)(／(日払いOK|寮費0円|社会保険完備)){1,2}／[23]0代在籍／即日$")

    def test_fits_50_by_dropping_box_word_then_shortest(self):
        p = pattern("パターン2(施策案)", SHEET_B)
        long_title = "あ" * 25
        t = gen().pattern_title(p, long_title, "二交代・夜勤なし", "遠方からの応募可能")
        self.assertLessEqual(g.js_len(t), g.TITLE_LIMIT)
        self.assertNotIn("遠方", t)
        self.assertIn(long_title, t)
        self.assertIn("二交代・夜勤なし", t)


class TestPlanColumn(unittest.TestCase):
    def test_plan_reads_title_pattern_and_key_stays_same_when_blank(self):
        head = ["実行日", "会社", "職種", "夜勤有無", "原稿数", "タイトルパターン"]
        rows = read_plan([head, ["", "A社", "1クルマ", "夜勤なし", "10", "パターン2(施策案)"],
                          ["", "A社", "1クルマ", "夜勤なし", "10", ""]], date(2026, 12, 14))
        self.assertEqual(rows[0].title_pattern, "パターン2(施策案)")
        self.assertTrue(rows[0].key.endswith("|パターン2(施策案)"))
        old = read_plan([head[:5], ["", "A社", "1クルマ", "夜勤なし", "10"]], date(2026, 12, 14))[0]
        self.assertEqual(rows[1].key.split("|", 1)[1], old.key.split("|", 1)[1])


class FakeWs:
    def __init__(self, values):
        self.values = values

    def get_all_values(self):
        return self.values


class FakeBook:
    def __init__(self, sheets, prefix_sources=None):
        self.sheets = sheets
        self.prefix_sources = prefix_sources or {}

    def _ws(self, name):
        if name not in self.sheets:
            raise KeyError(name)
        return FakeWs(self.sheets[name])

    def sources(self):
        return [(n, (lambda v=v: v)) for n, v in self.prefix_sources.items()]


class TestLoad(unittest.TestCase):
    def test_load_from_books(self):
        p = g.load_title_pattern(FakeBook({tp.SHEET: TABLE}), FakeBook({}, {"タイトル(施策案)": SHEET_B}),
                                 "パターン2(施策案)", log=lambda *a: None)
        self.assertEqual(len(p.pools["待遇"]), 2)

    def test_errors(self):
        main, base = FakeBook({tp.SHEET: TABLE}), FakeBook({}, {})
        with self.assertRaisesRegex(ValueError, "ありません"):
            g.load_title_pattern(main, base, "パターン9", log=lambda *a: None)
        with self.assertRaisesRegex(ValueError, "土台にありません"):
            g.load_title_pattern(main, base, "パターン2(施策案)", log=lambda *a: None)
        with self.assertRaisesRegex(ValueError, "シートがありません"):
            g.load_title_pattern(FakeBook({}), base, "パターン2(施策案)", log=lambda *a: None)


if __name__ == "__main__":
    unittest.main()
