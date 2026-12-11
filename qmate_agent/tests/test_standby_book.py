"""スタンバイキーワードのブック（standby_book）。本物のスプレッドシートには接続しない。"""
import unittest
from unittest import mock

from qmate_agent import standby_book


class TestStandbyBook(unittest.TestCase):
    def setUp(self):
        standby_book._CACHE.clear()
        self.addCleanup(standby_book._CACHE.clear)

    def test_from_values_strips_brackets_and_skips_header(self):
        vals = [["スタンバイタイトル"], ["＜ガッツリ稼ぐ＞"], ["＜かんたん系＞"], [""], ["＜ガッツリ稼ぐ＞"], ["急募"]]
        self.assertEqual(standby_book.from_values(vals), ["ガッツリ稼ぐ", "かんたん系", "急募"])

    def test_blank_setting_reads_nothing(self):
        with mock.patch("qmate_agent.sheet.Spreadsheet") as sp:
            self.assertEqual(standby_book.pick({"standby_book": {"spreadsheet_id": ""}}), "")
        sp.assert_not_called()

    def test_reads_once_and_picks(self):
        settings = {"standby_book": {"spreadsheet_id": "X", "sheet": "スタンバイタイトル"}}
        with mock.patch("qmate_agent.sheet.Spreadsheet") as sp:
            sp.return_value.table_or_none.return_value = [["見出し"], ["＜すぐ収入確保＞"]]
            self.assertEqual(standby_book.pick(settings), "すぐ収入確保")
            self.assertEqual(standby_book.pick(settings), "すぐ収入確保")
        self.assertEqual(sp.call_count, 1)
        sp.return_value.table_or_none.assert_called_once_with("スタンバイタイトル")

    def test_unreadable_book_falls_back(self):
        logs = []
        settings = {"standby_book": {"spreadsheet_id": "X"}}
        with mock.patch("qmate_agent.sheet.Spreadsheet", side_effect=RuntimeError("権限がありません")):
            self.assertEqual(standby_book.pick(settings, log=logs.append), "")
        self.assertTrue(any("読めませんでした" in m for m in logs))


if __name__ == "__main__":
    unittest.main()
