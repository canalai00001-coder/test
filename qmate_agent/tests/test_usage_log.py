"""両ツール共通の使用履歴（usage_log.py）の試験。本物のシートの代わりに、にせのシートを使う。"""
import csv
import io
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import tests  # noqa: F401  （本物のスプレッドシート・設定には触らない）
from qmate_agent import config, generator, usage_log

SETTINGS = {"usage_log": {"spreadsheet_id": "SID", "sheet": "使用履歴"}, "service_account_file": "x.json"}


class FakeSheet:
    def __init__(self, rows=None, query_ok=True, fail_append=False):
        self.id = 7
        self.rows = [list(usage_log.HEAD)] + [usage_log._norm(r) for r in (rows or [])]
        self.query_ok, self.fail_append, self.queries = query_ok, fail_append, []

    def get_all_values(self):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, **kw):
        if self.fail_append:
            raise RuntimeError("書けない")
        self.rows.extend(usage_log._norm(r) for r in rows)


class FakeClient:
    def __init__(self, sheet):
        self.sheet = sheet
        self.http_client = SimpleNamespace(session=SimpleNamespace(get=self._get))

    def open_by_key(self, sid):
        return SimpleNamespace(worksheet=lambda name: self.sheet)

    def _get(self, url, timeout=None):
        self.sheet.queries.append(url)
        if not self.sheet.query_ok:
            raise RuntimeError("問い合わせできない")
        import urllib.parse
        q = urllib.parse.unquote(url.split("tq=", 1)[1])
        areas = [p.split("'")[1] for p in q.split(" or ")]
        buf = io.StringIO()
        csv.writer(buf).writerows([self.sheet.rows[0]] + [r for r in self.sheet.rows[1:] if r[0] in areas])
        return SimpleNamespace(content=buf.getvalue().encode("utf-8"), raise_for_status=lambda: None)


def row(area, title, when, n="3", company="A社", cat="1クルマ", kind="職種名"):
    return usage_log.make_row(area, kind, company, cat, title, n, when=when, pc="PC1")


class TestUsageLog(unittest.TestCase):
    def setUp(self):
        usage_log._save_pending(config.STATE_DIR, [])

    def test_disabled_without_id(self):
        self.assertFalse(usage_log.enabled({"usage_log": {"spreadsheet_id": ""}}))
        self.assertFalse(usage_log.enabled({}))
        self.assertTrue(usage_log.enabled(SETTINGS))

    def test_read_only_wanted_areas(self):
        sheet = FakeSheet([row("Q通勤", "組立", "2026-12-01 10:00"), row("Q入寮", "検査", "2026-12-01 10:00"),
                           row("ヒトマネ", "梱包", "2026-12-01 10:00")])
        got = usage_log.read(FakeClient(sheet), SETTINGS, ["Q通勤"], config.STATE_DIR)
        self.assertEqual([r[4] for r in got], ["組立"])
        self.assertEqual(len(sheet.queries), 1)

    def test_read_falls_back_to_whole_sheet(self):
        sheet = FakeSheet([row("Q通勤", "組立", "2026-12-01 10:00"), row("Q入寮", "検査", "2026-12-01 10:00")],
                          query_ok=False)
        logs = []
        got = usage_log.read(FakeClient(sheet), SETTINGS, ["Q入寮"], config.STATE_DIR, log=logs.append)
        self.assertEqual([r[4] for r in got], ["検査"])
        self.assertIn("全部読みます", logs[0])

    def test_failed_append_is_kept_and_sent_next_time(self):
        sheet = FakeSheet(fail_append=True)
        client = FakeClient(sheet)
        self.assertFalse(usage_log.append(client, SETTINGS, [row("Q通勤", "組立", "2026-12-01 10:00")],
                                          config.STATE_DIR, log=lambda m: None))
        # 送れていない分も、読むときには入る（同じPCの次の予約が避けられる）
        self.assertEqual([r[4] for r in usage_log.read(client, SETTINGS, ["Q通勤"], config.STATE_DIR)], ["組立"])
        sheet.fail_append = False
        self.assertTrue(usage_log.append(client, SETTINGS, [row("Q通勤", "検査", "2026-12-02 10:00")], config.STATE_DIR))
        self.assertEqual([r[4] for r in sheet.rows[1:]], ["組立", "検査"])
        self.assertEqual(usage_log.pending(config.STATE_DIR), [])

    def test_title_table_keeps_latest_date_and_sums(self):
        table = usage_log.title_table([
            row("Q通勤", "組立", "2026-11-01 09:00", n="10"),
            row("Q通勤", "組立", "2026-12-03 09:00", n="5"),
            row("Q通勤", "組立", "2026-11-20 09:00", n="1"),
            ["Q通勤", "職種名", "A社", "1クルマ", "梱包", "2", "", "", "", "移行"],  # 日付の無い古い行
            row("ヒトマネ", "仕事", "2026-12-03 09:00", kind="仕事内容"),
        ])
        self.assertEqual(table, [["A社", "1クルマ", "組立", "3", "16", "2026-12-03 09:00"],
                                 ["A社", "1クルマ", "梱包", "1", "2", ""]])


class TestQmateUsesUsageLog(unittest.TestCase):
    def setUp(self):
        usage_log._save_pending(config.STATE_DIR, [])

    def test_30day_rule_reads_and_writes_common_sheet(self):
        sheet = FakeSheet([row("Q通勤", "組立", "2026-12-01 10:00"), row("Q入寮", "検査", "2026-12-01 10:00")])
        with mock.patch("qmate_agent.sheet._client", return_value=FakeClient(sheet)):
            usage = generator.read_title_usage(SETTINGS, {}, "通勤")
            self.assertEqual([r[2] for r in usage], ["組立"])
            used = generator.last_used(usage, "A社", "1クルマ")
            self.assertEqual(used["組立"], datetime(2026, 12, 1, 10, 0))
            generator.record_title_usage(dict(SETTINGS, pc_name="PC9"), {}, "入寮", "B社", "2ドカタ", {"足場": 4},
                                         datetime(2026, 12, 9, 8, 30))
        self.assertEqual(sheet.rows[-1], ["Q入寮", "職種名", "B社", "2ドカタ", "足場", "4", "", "", "2026-12-09 08:30", "PC9"])

    def test_without_setting_uses_base_sheet(self):
        written = {}
        base = SimpleNamespace(usage_rows=lambda s: [["A社", "1クルマ", "組立", 1, 3, "2026-12-01 10:00", 3, 3]],
                               write_usage=lambda s, rows: written.setdefault("rows", rows))
        self.assertEqual(generator.read_title_usage({}, {}, "通勤", base=base)[0][2], "組立")
        generator.record_title_usage({}, {}, "通勤", "A社", "1クルマ", {"組立": 2}, datetime(2026, 12, 9), base=base)
        self.assertEqual(written["rows"][0][3:5], [2.0, 5.0])


if __name__ == "__main__":
    unittest.main()


class TestCombinedBase(unittest.TestCase):
    """総合土台（シート名の頭に Q通勤_ などを付けた1冊）は「ID#頭の文字」で、その頭のシートだけを読む。"""
    def book(self, prefix_id):
        from qmate_agent import sheet
        names = ["Q通勤_職種名", "Q通勤_会社情報", "Q入寮_職種名", "スタンバイタイトル"]
        wss = [SimpleNamespace(title=n, get_all_values=lambda value_render_option=None, n=n: [[n]]) for n in names]
        s = sheet.Spreadsheet({"spreadsheet_id": prefix_id, "service_account_file": "x"})
        s._book = SimpleNamespace(worksheets=lambda: wss, worksheet=lambda n: next(w for w in wss if w.title == n))
        return s

    def test_sources_are_own_sheets_without_prefix(self):
        s = self.book("SOGO#Q通勤_")
        self.assertEqual(s.book_id, "SOGO")
        self.assertEqual([(n, get()) for n, get in s.sources()], [("職種名", [["Q通勤_職種名"]]),
                                                                  ("会社情報", [["Q通勤_会社情報"]])])
        self.assertEqual(s.table_or_none("職種名"), [["Q通勤_職種名"]])

    def test_plain_id_reads_everything(self):
        s = self.book("OLD")
        self.assertEqual(len(s.sources()), 4)

    def test_combined_base_needs_usage_log(self):
        with self.assertRaises(ValueError):
            generator.read_title_usage({}, {}, "通勤", base=self.book("SOGO#Q通勤_"))
        with self.assertRaises(ValueError):
            self.book("SOGO#Q通勤_").write_usage("アカウント×職種名_使用履歴", [])

    def test_main_book_with_prefix_uses_own_sheets(self):
        """入寮の本体を Q-mate のブックに寄せたとき（"ID#Q入寮_"）、実行設定・出力シートは頭の付いた方だけを見る。"""
        from qmate_agent import sheet
        names = ["実行設定", "Q入寮_実行設定", "出力_通勤", "Q入寮_出力_入寮"]
        wss = [SimpleNamespace(title=n, get_all_values=lambda value_render_option=None, n=n: [[n]]) for n in names]
        added = []
        s = sheet.Spreadsheet({"spreadsheet_id": "MAIN#Q入寮_", "service_account_file": "x",
                               "config_sheet": "実行設定", "output_sheet_prefix": "出力_"})
        s._book = SimpleNamespace(worksheets=lambda: wss, worksheet=lambda n: next(w for w in wss if w.title == n),
                                  add_worksheet=lambda title, **kw: added.append(title) or SimpleNamespace(update=lambda *a, **k: None))
        self.assertEqual(s.config_table(), [["Q入寮_実行設定"]])
        self.assertEqual(s.output_sheet_names(), ["出力_入寮"])
        self.assertEqual(s.manuscript("出力_入寮").name, "出力_入寮")
        s.write_output_sheet("出力_新", [["a"]])
        self.assertEqual(added, ["Q入寮_出力_新"])
        plain = sheet.Spreadsheet({"spreadsheet_id": "MAIN", "service_account_file": "x", "output_sheet_prefix": "出力_"})
        plain._book = s._book
        self.assertEqual(plain.output_sheet_names(), ["出力_通勤"])
