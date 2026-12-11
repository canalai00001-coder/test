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


class FakeCommonSheet:
    """共通の使用履歴（総合使用履歴の「使用履歴」）の代わり。絞り込みの問い合わせは使えない作りにして、全部読みで試す。"""
    def __init__(self, rows=None):
        from hitomane_agent import usage_log
        self.id = 1
        self.rows = [list(usage_log.HEAD)] + [list(r) for r in (rows or [])]

    def get_all_values(self):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, **kw):
        self.rows.extend(list(r) for r in rows)


class FakeClient:
    def __init__(self, sheet):
        from types import SimpleNamespace
        self.sheet = sheet
        self.http_client = SimpleNamespace(session=SimpleNamespace(get=self._refuse))

    def _refuse(self, *a, **k):
        raise RuntimeError("問い合わせは使わない")

    def open_by_key(self, sid):
        from types import SimpleNamespace
        return SimpleNamespace(worksheet=lambda name: self.sheet)


class TestCommonUsageLog(TestSharedUsage):
    """settings の usage_log があるときは、Q-mate と共通の使用履歴に区分「ヒトマネ」で書き、そこから読む。"""
    def setUp(self):
        super().setUp()
        self.settings["usage_log"] = {"spreadsheet_id": "COMMON", "sheet": "使用履歴"}
        # 今のPCは、このPCの古い記録（usage_local.json）を「ツール使用履歴」へ移し済み（それも共通の使用履歴へ写してある）
        (self.state / shared_usage.MIGRATED).write_text('{"migrated_at": "2026-12-07T10:00:00"}', encoding="utf-8")
        self.common = FakeCommonSheet([
            ["ヒトマネ通常土台", "仕事内容", "A社", "6重め", "通常の土台で使った内容", "1", "", "", "2026-11-01 09:00", "移行"],
            ["ヒトマネ施策土台", "勤務地", "A社", "6重め", "施策で使った職種名", "", "京都府", "京都市", "2026-11-01 09:00", "移行"],
            ["Q通勤", "職種名", "A社", "6重め", "Q-mateの職種名", "5", "", "", "2026-12-08 09:00", "PC-Q"],
        ])
        p = mock.patch.object(shared_usage, "_client", return_value=FakeClient(self.common))
        p.start()
        self.addCleanup(p.stop)
        old = mock.patch.object(shared_usage, "_worksheet", side_effect=AssertionError("ツール使用履歴は使わない"))
        old.start()
        self.addCleanup(old.stop)

    # 「ツール使用履歴」を使う前提の試験は、ここでは流さない
    test_record_goes_to_sheet_and_other_pc_sees_it = None
    test_failed_send_is_kept_and_sent_next_time = None
    test_unreadable_sheet_falls_back_to_this_pc = None
    test_old_local_records_are_migrated_once = None
    test_merge_usage_avoids_other_pc_titles = None

    def test_record_goes_to_common_sheet_as_hitomane(self):
        plan.record_usage(META)
        new = self.common.rows[4:]
        self.assertEqual([r[:2] for r in new], [["ヒトマネ", "職種名"], ["ヒトマネ", "仕事内容"], ["ヒトマネ", "勤務地"]])
        self.assertEqual(new[0][9], "PC-A")

    def test_normal_and_shisaku_read_their_own_base_rows(self):
        plan.record_usage(META)
        normal = shared_usage.load(areas=("ヒトマネ", "ヒトマネ通常土台"), log=self.logs.append)
        shisaku = shared_usage.load(areas=("ヒトマネ", "ヒトマネ施策土台"), log=self.logs.append)
        self.assertIn(["A社", "6重め", "通常の土台で使った内容"], normal["contents"])
        self.assertNotIn(["A社", "6重め", "通常の土台で使った内容"], shisaku["contents"])
        self.assertEqual([l[4] for l in shisaku["locations"]], ["施策で使った職種名", "部品の組立"])
        self.assertEqual([l[4] for l in normal["locations"]], ["部品の組立"])
        # ツールで入稿した分は通常・施策のどちらも避ける。Q-mate の行は読まない
        for d in (normal, shisaku):
            self.assertIn(["A社", "6重め", "部品を組み立てます"], d["contents"])
            self.assertNotIn("Q-mateの職種名", [t[2] for t in d["titles"]])

    def test_old_pending_rows_go_to_common_sheet(self):
        (self.state / shared_usage.PENDING).write_text(json.dumps(
            [["仕事内容", "A社", "6重め", "前に送れなかった内容", "", "", "", "2026-12-01 09:00", "PC-A"]],
            ensure_ascii=False), encoding="utf-8")
        data = shared_usage.load(areas=("ヒトマネ", "ヒトマネ通常土台"), log=self.logs.append)
        self.assertIn(["A社", "6重め", "前に送れなかった内容"], data["contents"])
        plan.record_usage(META)
        self.assertIn("前に送れなかった内容", [r[4] for r in self.common.rows if r[0] == "ヒトマネ"])
        self.assertEqual(json.loads((self.state / shared_usage.PENDING).read_text(encoding="utf-8")), [])

    def test_unreadable_common_sheet_stops(self):
        with mock.patch.object(shared_usage, "_client", side_effect=RuntimeError("つながりません")):
            with self.assertRaises(RuntimeError) as cm:
                shared_usage.load(log=self.logs.append)
        self.assertIn("作るのをやめました", str(cm.exception))

    def test_merge_usage_uses_titles_from_common_sheet(self):
        from hitomane_agent import generator
        self.common.rows.append(["ヒトマネ通常土台", "職種名", "A社", "6重め", "前に使った職種名", "10", "", "",
                                 "2026-12-08 09:00", "移行"])
        usage = plan.merge_usage(generator.Usage())
        self.assertEqual([r[2] for r in usage.title_rows], ["前に使った職種名"])
        self.assertEqual(usage.content_used["A社||6重め"], {"通常の土台で使った内容"})


if __name__ == "__main__":
    unittest.main()
