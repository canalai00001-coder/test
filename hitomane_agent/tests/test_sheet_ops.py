"""ヒトマネ_取り下げ予定表・ヒトマネ_ステータス変更：行の読み方、残すメモ、ステータスの書き換え、sheet-ops を通しで。"""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from hitomane_agent import __main__ as cli
from hitomane_agent import config, sheet_ops, takedown
from hitomane_agent.checks import Manuscript
from hitomane_agent.csv_export import read_csv
from tests import fake_hitomane
from tests.samples import row, table

BRANCH = {"code": "B001", "name": "CB株式会社"}
TODAY = date(2026, 12, 14)


def exported(*rows):
    return Manuscript("取り出し", table(*rows))


H = sheet_ops.HEADERS


class TestRead(unittest.TestCase):
    def test_rows(self):
        t = [H,
             ["2026/12/14", "CB", "2026/10/01", "2026/10/31", "", "残す、A社\nB", "取り下げ", "", ""],
             ["", "", "", "", "", "", "", "", ""],
             ["12/15", "CB", "", "", "メモ1、メモ2", "", "掲載", "変更済み", ""],
             ["2026/12/14", "CB", "", "", "", "", "", "", ""],
             ["2026/12/14", "CB", "", "", "x", "", "削除", "", ""]]
        rows = sheet_ops.read_plan(t, TODAY)
        self.assertEqual([r.row for r in rows], [2, 4, 5, 6])
        self.assertEqual(rows[0].keep, ("残す", "A社", "B"))
        self.assertTrue(rows[0].is_takedown)
        self.assertIsNone(rows[0].problem())
        self.assertEqual((rows[1].run_date, rows[1].memos, rows[1].to_status), (date(2026, 12, 15), ("メモ1", "メモ2"), "掲載"))
        self.assertIsNone(rows[1].problem())
        self.assertEqual(rows[1].span(TODAY), (date(2000, 1, 1), TODAY))
        self.assertIn("変更後ステータス", rows[2].problem())
        self.assertIn("読めません", rows[3].problem())
        self.assertNotEqual(rows[0].key, rows[1].key)

    def test_missing_headers(self):
        self.assertEqual(sheet_ops.read_plan([["会社"], ["CB"]], TODAY), [])


class TestKeepMemo(unittest.TestCase):
    def test_keep_memo_rows_are_skipped(self):
        cond = takedown.Conditions(date(2026, 10, 1), date(2026, 10, 31), keep=("残す",))
        res = takedown.rewrite(exported(
            row(**{"募集番号": "a", "拠点": "CB株式会社", "開始日": "2026/10/05", "メモ": "普通"}),
            row(**{"募集番号": "b", "拠点": "CB株式会社", "開始日": "2026/10/05", "メモ": "これは残す原稿"})),
            cond, BRANCH, TODAY)
        self.assertEqual([r["募集番号"] for r in res.manuscript.rows], ["a"])
        self.assertEqual(res.skipped, {"残すメモ": 1})
        self.assertIn("残すメモ「残す」", cond.describe())


class TestRewriteStatus(unittest.TestCase):
    def go(self, to, *rows, memos=("対象",), keep=()):
        cond = takedown.Conditions(date(2000, 1, 1), TODAY, posted_only=False, keep=keep, memos=memos)
        return takedown.rewrite_status(exported(*rows), cond, BRANCH, to, TODAY)

    def test_to_hidden_keeps_dates(self):
        res = self.go("非掲載",
                      row(**{"募集番号": "a", "拠点": "CB株式会社", "開始日": "2026/12/01", "終了日": "2027/12/01", "メモ": "対象"}),
                      row(**{"募集番号": "b", "拠点": "CB株式会社", "開始日": "2026/12/01", "メモ": "ほか"}),
                      row(**{"募集番号": "c", "拠点": "CB株式会社", "開始日": "2026/12/01", "ステータス": "非掲載", "メモ": "対象"}),
                      row(**{"募集番号": "d", "拠点": "ほかの会社", "開始日": "2026/12/01", "メモ": "対象"}),
                      row(**{"募集番号": "e", "拠点": "CB株式会社", "開始日": "2026/12/01", "メモ": "対象・残す"}),
                      keep=("残す",))
        self.assertEqual([(r["募集番号"], r["ステータス"], r["開始日"], r["終了日"]) for r in res.manuscript.rows],
                         [("a", "非掲載", "2026/12/01", "2027/12/01")])
        self.assertEqual(res.skipped, {"メモが合わない": 1, "すでに非掲載": 1, "拠点が違う": 1, "残すメモ": 1})

    def test_blank_memos_means_all(self):
        res = self.go("非掲載", row(**{"募集番号": "a", "拠点": "CB株式会社", "開始日": "2026/12/01", "メモ": "なんでも"}),
                      memos=())
        self.assertEqual(len(res.manuscript.rows), 1)

    def test_to_posted_redates_expired(self):
        res = self.go("掲載",
                      row(**{"募集番号": "a", "拠点": "CB株式会社", "ステータス": "非掲載", "開始日": "2024/12/14",
                             "終了日": "2024/12/14", "メモ": "対象"}),
                      row(**{"募集番号": "b", "拠点": "CB株式会社", "ステータス": "非掲載", "開始日": "2026/12/01",
                             "終了日": "2027/12/01", "メモ": "対象"}))
        got = {r["募集番号"]: (r["ステータス"], r["開始日"], r["終了日"]) for r in res.manuscript.rows}
        self.assertEqual(got, {"a": ("掲載", "2026/12/14", "2027/12/14"), "b": ("掲載", "2026/12/01", "2027/12/01")})
        self.assertIn("1件", res.new_date)


class FakeSheet:
    """にせのブック（worksheet(name) が get_all_values / row_values / batch_update を持つ）。"""

    def __init__(self, tables):
        self.tables = tables

    def worksheet(self, name):
        import gspread
        if name not in self.tables:
            raise gspread.WorksheetNotFound(name)
        t = self.tables[name]

        def batch_update(items):
            from gspread.utils import a1_to_rowcol
            for it in items:
                r, c = a1_to_rowcol(it["range"])
                while len(t) < r:
                    t.append([])
                while len(t[r - 1]) < c:
                    t[r - 1].append("")
                t[r - 1][c - 1] = it["values"][0][0]
        return SimpleNamespace(get_all_values=lambda: [list(x) for x in t], row_values=lambda n: list(t[n - 1]),
                               batch_update=batch_update)


def job(code, start, status="掲載", memo="", end="2027/10/01"):
    return row(**{"募集番号": code, "開始日": start, "終了日": end, "ステータス": status, "拠点": "CB株式会社", "メモ": memo})


class TestSheetOpsCli(unittest.TestCase):
    def setUp(self):
        self.srv, self.st, url = fake_hitomane.start()
        self.addCleanup(self.srv.shutdown)
        self.st.jobs = [job("a", "2026/10/01"), job("b", "2026/10/20", memo="残す"), job("c", "2026/11/01", memo="夏"),
                        job("d", "2026/10/15", "非掲載", memo="夏")]
        today = f"{date.today():%Y/%m/%d}"
        self.book = FakeSheet({"ヒトマネ_ステータス変更": [
            H,
            [today, "canal", "2026/10/01", "2026/10/31", "", "残す", "取り下げ", "", ""],
            [today, "canal", "", "", "夏", "", "非掲載", "", ""],
            ["2099/01/01", "canal", "", "", "夏", "", "掲載", "", ""]]})
        d = Path(tempfile.mkdtemp())
        settings = config.load("settings.json")
        settings["hitomane"].update({"timeout_ms": 20000, "poll_interval_ms": 10, "export_poll_times": 5,
                                     "import_poll_times": 5})
        settings["run_lock"] = {"stale_hours": 3}
        real_load = config.load
        patches = [
            mock.patch.object(config, "OUTPUT_DIR", d / "output"),
            mock.patch.object(config, "STATE_DIR", d / "state"),
            mock.patch.object(config, "load", side_effect=lambda n: settings if n == "settings.json" else real_load(n)),
            mock.patch.object(config, "gspread_client", lambda p: SimpleNamespace(open_by_key=lambda k: self.book)),
            mock.patch.object(cli, "_check_combined", lambda s: None),
            mock.patch("hitomane_agent.run_lock.time.sleep", lambda s: None),
            mock.patch("hitomane_agent.accounts.companies", lambda s: [{"company": "canal", "code": "m66w"}]),
            mock.patch("hitomane_agent.accounts.find_company", lambda cs, name: cs[0]),
            mock.patch("hitomane_agent.accounts.login_info",
                       lambda s, book=None, company=None: {"login_id": "Minami", "password": "pw", "url": url,
                                                           "company": "canal benefits株式会社", "code": "m66w"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["sheet-ops", "--yes", *argv])
        return code, buf.getvalue()

    def result(self, sheet, r):
        t = self.book.tables[sheet]
        return t[r - 1][[sheet_ops.header_name(h) for h in t[0]].index("実行結果")]

    def test_dry_run_changes_nothing(self):
        code, out = self.run_cli("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.st.imports, [])
        self.assertEqual(self.result("ヒトマネ_ステータス変更", 2), "")
        self.assertIn("取り下げる原稿: 1件", out)  # b は残すメモ
        self.assertIn("変える原稿: 1件", out)       # c だけ（d はすでに非掲載）

    def test_runs_today_rows_and_writes_results(self):
        code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.st.imports), 2)
        td = read_csv(self.st.imports[0]["file"], "x")
        self.assertEqual([(r["募集番号"], r["ステータス"]) for r in td.rows], [("a", "非掲載")])
        stc = read_csv(self.st.imports[1]["file"], "x")
        self.assertEqual([(r["募集番号"], r["ステータス"], r["終了日"]) for r in stc.rows], [("c", "非掲載", "2027/10/01")])
        self.assertTrue(self.result("ヒトマネ_ステータス変更", 2).startswith("取り下げ済み"))
        self.assertTrue(self.result("ヒトマネ_ステータス変更", 3).startswith("変更済み（→非掲載）"))
        self.assertEqual(self.result("ヒトマネ_ステータス変更", 4), "")  # 実行日が先の行は動かさない
        code, out = self.run_cli()  # 2回目は実行済みとして飛ばす
        self.assertEqual(len(self.st.imports), 2)

    def test_one_row_only(self):
        code, out = self.run_cli("--row", "4", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertNotIn("ステータス変更 2行目", out)
        self.assertIn("変える原稿: 1件", out)  # d（非掲載 → 掲載）
