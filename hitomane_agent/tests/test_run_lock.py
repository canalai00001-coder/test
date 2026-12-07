"""「実行中」の印をたくさんの行にまとめて書く（run_lock・plan.write_results）。Google には接続しない。

2026-12-07：40行に1行ずつ印を書いたら、そのたびに見出しを読み直して Google の
「1分に60回まで」の読み込み上限（429）を超え、印だけ残して止まった。"""
import unittest
from datetime import datetime
from unittest import mock

from hitomane_agent import plan, run_lock

NOW = datetime(2026, 12, 7, 15, 20)


class ManyBook:
    """write_plan_results を持つ予定表（まとめ書きの回数を数える）。"""

    def __init__(self, n):
        self.table = [["実行日", "実行結果"]] + [["", ""] for _ in range(n)]
        self.single, self.batches = 0, 0

    def plan_table(self, sheet=None):
        return [list(r) for r in self.table]

    def write_plan_result(self, row, text, sheet=None):
        self.single += 1
        self.table[row - 1][1] = text

    def write_plan_results(self, rows, text, sheet=None):
        self.batches += 1
        for r in rows:
            self.table[r - 1][1] = text


class TestBatchClaim(unittest.TestCase):
    def test_forty_rows_one_write(self):
        b = ManyBook(52)
        got, skipped = run_lock.claim_many(b, list(range(14, 54)), {"pc_name": "PC-A"}, now=NOW, wait=0)
        self.assertEqual(got, list(range(14, 54)))
        self.assertEqual(skipped, {})
        self.assertEqual((b.batches, b.single), (1, 0))


class FakeWs:
    def __init__(self):
        self.reads, self.batches = 0, []

    def row_values(self, i):
        self.reads += 1
        return ["実行日", "会社", "実行結果"]

    def batch_update(self, data):
        self.batches.append(data)


class TestWriteResults(unittest.TestCase):
    def test_one_read_one_write(self):
        ws = FakeWs()
        book = mock.Mock(worksheet=mock.Mock(return_value=ws))
        plan.write_results(book, [14, 15, 16], "実行中")
        self.assertEqual(ws.reads, 1)
        self.assertEqual(len(ws.batches), 1)
        self.assertEqual([d["range"] for d in ws.batches[0]], ["C14", "C15", "C16"])

    def test_retry_on_quota(self):
        calls = []

        def fn():
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("APIError: [429]: Quota exceeded")
            return "ok"
        with mock.patch("time.sleep") as sleep:
            self.assertEqual(plan._retry(fn), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_other_errors_are_not_retried(self):
        with self.assertRaises(ValueError):
            plan._retry(lambda: (_ for _ in ()).throw(ValueError("x")))


if __name__ == "__main__":
    unittest.main()
