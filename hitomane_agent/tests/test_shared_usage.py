"""使った職種名・仕事内容・勤務地をPC同士で共有する（shared_usage）。Google には接続しない。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hitomane_agent import config, plan, shared_usage


class FakeWs:
    def __init__(self, rows=None):
        self.rows = [list(shared_usage.HEAD)] + (rows or [])

    def get_all_values(self):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, value_input_option=None):
        self.rows.extend(list(r) for r in rows)


META = {"company": "A社", "category": "6重め", "title_counts": [{"部品の組立": 30}],
        "content_counts": [{"部品を組み立てます": 30}],
        "loc_records": [["A社", "6重め", "大阪府", "堺市", "部品の組立", "2026-12-07 10:00"]]}


class TestSharedUsage(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "STATE_DIR", d)
        p.start()
        self.addCleanup(p.stop)
        self.state = d
        self.settings = {"pc_name": "PC-A", "spreadsheet_id": "x", "service_account_file": "none.json"}
        p = mock.patch.object(config, "load", return_value=self.settings)
        p.start()
        self.addCleanup(p.stop)
        self.logs = []

    def use_sheet(self, ws):
        p = mock.patch.object(shared_usage, "_worksheet", return_value=ws)
        p.start()
        self.addCleanup(p.stop)

    def broken_sheet(self):
        p = mock.patch.object(shared_usage, "_worksheet", side_effect=RuntimeError("つながりません"))
        p.start()
        self.addCleanup(p.stop)

    def test_record_goes_to_sheet_and_other_pc_sees_it(self):
        ws = FakeWs()
        self.use_sheet(ws)
        plan.record_usage(META)
        kinds = [r[0] for r in ws.rows[1:]]
        self.assertEqual(kinds, ["職種名", "仕事内容", "勤務地"])
        self.assertEqual(ws.rows[1][8], "PC-A")
        # 別のPC（このPCの記録が空）から読んでも見える
        (self.state / "usage_local.json").unlink()
        data = shared_usage.load(log=self.logs.append)
        self.assertEqual(data["titles"][0][:3], ["A社", "6重め", "部品の組立"])
        self.assertEqual(data["contents"], [["A社", "6重め", "部品を組み立てます"]])
        self.assertEqual(data["locations"][0][:5], ["A社", "6重め", "大阪府", "堺市", "部品の組立"])

    def test_failed_send_is_kept_and_sent_next_time(self):
        self.broken_sheet()
        plan.record_usage(META)
        self.assertEqual(len(json.loads((self.state / shared_usage.PENDING).read_text(encoding="utf-8"))), 3)
        mock.patch.stopall()
        ws = FakeWs()
        with mock.patch.object(config, "STATE_DIR", self.state), mock.patch.object(config, "load", return_value=self.settings), \
                mock.patch.object(shared_usage, "_worksheet", return_value=ws):
            shared_usage.record({"titles": [], "contents": [["A社", "6重め", "検品します"]], "locations": []}, self.settings)
            self.assertEqual(len(ws.rows) - 1, 4)  # 前に送れなかった3行＋今回の1行
            self.assertEqual(json.loads((self.state / shared_usage.PENDING).read_text(encoding="utf-8")), [])

    def test_unreadable_sheet_falls_back_to_this_pc(self):
        self.broken_sheet()
        plan.record_usage(META)
        data = shared_usage.load(log=self.logs.append)
        self.assertEqual(data["titles"][0][2], "部品の組立")
        self.assertTrue(any("読めませんでした" in m for m in self.logs))

    def test_old_local_records_are_migrated_once(self):
        (self.state / "usage_local.json").write_text(json.dumps(
            {"titles": [["B社", "5半導体", "検査", "1", "10", "2026-11-30 09:00"]], "contents": []}), encoding="utf-8")
        ws = FakeWs()
        self.use_sheet(ws)
        shared_usage.load(log=self.logs.append)
        shared_usage.load(log=self.logs.append)
        self.assertEqual([r[:4] for r in ws.rows[1:]], [["職種名", "B社", "5半導体", "検査"]])

    def test_merge_usage_avoids_other_pc_titles(self):
        ws = FakeWs([["仕事内容", "A社", "6重め", "ほかのPCで使った内容", "", "", "", "2026-12-07 09:00", "PC-B"]])
        self.use_sheet(ws)
        data = shared_usage.load(log=self.logs.append)
        self.assertEqual(data["contents"], [["A社", "6重め", "ほかのPCで使った内容"]])


if __name__ == "__main__":
    unittest.main()
