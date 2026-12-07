"""ほかのPCと同じ予定表の行を同時に実行しないための「実行中」の印（run_lock）。Google には接続しない。"""
import unittest
from datetime import datetime

from qmate_agent import run_lock

NOW = datetime(2026, 12, 7, 10, 0)


class Book:
    """予定表1枚（見出し＋行）。write_plan_result で実行結果列を書く。"""

    def __init__(self, results: dict[int, str], steal: dict[int, str] | None = None):
        self.table = [["実行日", "会社", "実行結果"]] + [["", "A社", results.get(i, "")] for i in range(2, 8)]
        self.steal = steal or {}  # 印を書いた直後に、ほかのPCが上書きする内容
        self.writes = []

    def plan_table(self, sheet=None):
        return [list(r) for r in self.table]

    def write_plan_result(self, row, text, sheet=None):
        self.writes.append((row, text))
        self.table[row - 1][2] = text
        if row in self.steal and text.startswith("実行中"):
            self.table[row - 1][2] = self.steal.pop(row)


S = {"pc_name": "PC-A"}


class TestRunLock(unittest.TestCase):
    def test_free_row_is_claimed(self):
        b = Book({})
        self.assertEqual(run_lock.claim(b, [3], S, now=NOW, wait=0), "")
        self.assertRegex(b.table[2][2], r"^実行中（PC-A・12/07 10:00〜）#\w+$")

    def test_done_row_is_skipped(self):
        b = Book({3: "入稿済み（12/07 09:00）出力_G予定3"})
        self.assertIn("実行済み", run_lock.claim(b, [3], S, now=NOW, wait=0))
        self.assertEqual(b.writes, [])

    def test_force_ignores_done_but_not_running(self):
        b = Book({3: "取り下げ済み（12/07 09:00）100件", 4: "実行中（PC-B・12/07 09:30〜）#abc123"})
        self.assertEqual(run_lock.claim(b, [3], S, force=True, now=NOW, wait=0), "")
        self.assertIn("PC-B のPCが実行中", run_lock.claim(b, [4], S, force=True, now=NOW, wait=0))

    def test_failed_row_can_run_again(self):
        b = Book({3: "失敗（12/07 09:00）入稿に失敗しました"})
        self.assertEqual(run_lock.claim(b, [3], S, now=NOW, wait=0), "")

    def test_old_mark_is_ignored(self):
        b = Book({3: "実行中（PC-B・12/07 06:00〜）#abc123"})  # 4時間前に止まったまま
        self.assertEqual(run_lock.claim(b, [3], S, now=NOW, wait=0), "")

    def test_lost_race_gives_way(self):
        b = Book({}, steal={4: "実行中（PC-B・12/07 10:00〜）#ffffff"})
        why = run_lock.claim(b, [3, 4], S, now=NOW, wait=0)
        self.assertIn("同時に実行", why)
        self.assertEqual(b.table[2][2], "")  # 取れた方の印は消して譲る
        self.assertTrue(b.table[3][2].startswith("実行中（PC-B"))

    def test_group_skipped_if_any_row_busy(self):
        b = Book({5: "実行中（PC-B・12/07 09:50〜）#abc123"})
        self.assertIn("PC-B", run_lock.claim(b, [4, 5], S, now=NOW, wait=0))
        self.assertEqual(b.writes, [])

    def test_same_pc_other_process(self):
        b = Book({3: "実行中（PC-A・12/07 09:50〜）#abc123"})
        self.assertIn("このPCのほかの実行", run_lock.claim(b, [3], S, now=NOW, wait=0))


class TestBatchWrite(unittest.TestCase):
    def test_book_with_batch_writes_once(self):
        # 2026-12-07 ヒトマネで、40行に1行ずつ印を書いて Google の読み込み上限（429）に当たったため
        b = Book({})
        got = []
        b.write_plan_results = lambda rows, text, sheet=None: got.append(list(rows)) or [
            b.table[r - 1].__setitem__(2, text) for r in rows]
        self.assertEqual(run_lock.claim(b, [3, 4, 5], S, now=NOW, wait=0), "")
        self.assertEqual(got, [[3, 4, 5]])
        self.assertEqual(b.writes, [])


if __name__ == "__main__":
    unittest.main()
