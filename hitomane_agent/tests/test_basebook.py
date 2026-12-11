"""総合土台（シート名の頭に H通常_ などを付けた1冊）を、頭を外した名前で読む（basebook）。"""
import unittest
from types import SimpleNamespace

import tests  # noqa: F401
from hitomane_agent import basebook


class FakeBook:
    def __init__(self, names):
        self.names, self.asked = names, []

    def worksheets(self):
        return [SimpleNamespace(title=n, id=i) for i, n in enumerate(self.names)]

    def values_batch_get(self, ranges, params=None):
        self.asked.append(list(ranges))
        return {"valueRanges": [{"range": r, "values": [[r]]} for r in ranges]}

    def values_get(self, a1, params=None):
        self.asked.append([a1])
        return {"range": a1, "values": [[a1]]}


class TestPrefixedBook(unittest.TestCase):
    def setUp(self):
        self.raw = FakeBook(["H通常_職種名", "H通常_1クルマ", "H施策_職種名", "スタンバイタイトル", "Q通勤_職種名"])
        self.book = basebook.PrefixedBook(self.raw, "H通常_")

    def test_only_own_sheets_without_prefix(self):
        self.assertEqual([w.title for w in self.book.worksheets()], ["職種名", "1クルマ"])

    def test_ranges_are_read_from_real_sheets(self):
        res = self.book.values_batch_get(["'職種名'", "'1クルマ'!A2:F"])
        self.assertEqual(self.raw.asked[-1], ["'H通常_職種名'", "'H通常_1クルマ'!A2:F"])
        # 返ってきた範囲の名前は頭を外す（generator.load_base が名前で受け取るため）
        self.assertEqual([vr["range"] for vr in res["valueRanges"]], ["'職種名'", "'1クルマ'!A2:F"])
        self.assertEqual(self.book.values_get("'1クルマ'!A2:O")["range"], "'1クルマ'!A2:O")

    def test_quote_in_sheet_name(self):
        self.book.values_get("'A''s'!A1")
        self.assertEqual(self.raw.asked[-1], ["'H通常_A''s'!A1"])

    def test_settings(self):
        self.assertEqual(basebook.book_id({}, "通常"), basebook.DEFAULTS["通常"])
        self.assertFalse(basebook.uses_combined({}))
        s = {"base_books": {"通常": "SOGO#H通常_", "施策": "", "分類": ""}}
        self.assertTrue(basebook.uses_combined(s))
        opened = []
        client = SimpleNamespace(open_by_key=lambda sid: opened.append(sid) or self.raw)
        self.assertIsInstance(basebook.open_book(client, s, "通常"), basebook.PrefixedBook)
        self.assertIs(basebook.open_book(client, s, "施策"), self.raw)
        self.assertEqual(opened, ["SOGO", basebook.DEFAULTS["施策"]])


if __name__ == "__main__":
    unittest.main()
