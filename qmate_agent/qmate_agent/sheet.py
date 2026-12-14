"""スプレッドシートの読み書き（サービスアカウント経由）。

GAS が作った「出力_…」シートを読み、検品シートの判定を確認し、
AIチェックの結果を「AIチェック結果」シートに書き出す。
"""
import csv
from pathlib import Path

from .checks import Manuscript
from .config import ROOT


# 1回の実行のあいだ、土台など変わらないシートの値を使い回す（{(スプレッドシートID, シート名): 値}）。
# 行ごとに土台を全部読み直すと、Google の「1分あたりの読み取り回数」の上限を超えるため
_VALUES: dict = {}
_TITLES: dict = {}


def _client(filename: str):
    import gspread

    try:
        # 「読み取り回数の上限」（429）などのときは、少し待ってから自動でやり直す
        from gspread.http_client import BackOffHTTPClient
        return gspread.service_account(filename=filename, http_client=BackOffHTTPClient)
    except ImportError:
        return gspread.service_account(filename=filename)


def split_id(spreadsheet_id: str) -> tuple[str, str]:
    """「ID#頭の文字」を (ID, 頭の文字) に分ける。総合土台（いくつもの土台を1冊にまとめ、シート名の頭に
    「Q通勤_」「Q入寮_」を付けたブック）は "1Vfq…#Q通勤_" のように書くと、その頭のシートだけを、頭を外した名前で読む。"""
    sid, _, prefix = str(spreadsheet_id or "").partition("#")
    return sid.strip(), prefix


class Spreadsheet:
    def __init__(self, settings: dict):
        self.settings = settings
        self._book = None
        self.book_id, self.sheet_prefix = split_id(settings.get("spreadsheet_id", ""))

    @property
    def book(self):
        if self._book is None:
            import gspread

            self._book = _client(str(ROOT / self.settings["service_account_file"])).open_by_key(self.book_id)
        return self._book

    def _real(self, name: str) -> str:
        """ツールの言うシート名 → ブックでの名前（"ID#頭の文字" のときは頭を付ける）。"""
        return self.sheet_prefix + name

    def _ws(self, name: str):
        import gspread

        try:
            return self.book.worksheet(self._real(name))
        except gspread.WorksheetNotFound:
            # 入稿予定表の名前を変えたとき（plan_sheet_old_names）。シートの名前を変えるのと、
            # 各PCのツールの更新の順番がずれても止まらないよう、前の名前でも探す
            if name != self.settings.get("plan_sheet"):
                raise
            for old in self.settings.get("plan_sheet_old_names", []):
                try:
                    return self.book.worksheet(self._real(old))
                except gspread.WorksheetNotFound:
                    continue
            raise

    def _add_ws(self, name: str, **kw):
        return self.book.add_worksheet(self._real(name), **kw)

    def output_sheet_names(self) -> list[str]:
        prefix = self._real(self.settings["output_sheet_prefix"])
        return [ws.title[len(self.sheet_prefix):] for ws in self.book.worksheets() if ws.title.startswith(prefix)]

    def manuscript(self, name: str) -> Manuscript:
        return Manuscript(name, self._ws(name).get_all_values())

    def inspection_verdicts(self) -> dict[str, str]:
        """検品シートの {シート名: 判定}。検品シートがなければ空。"""
        import gspread

        s = self.settings
        try:
            table = self._ws(s["inspection_sheet"]).get_all_values()
        except gspread.WorksheetNotFound:
            return {}
        if not table:
            return {}
        head = table[0]
        ni, vi = head.index(s["inspection_name_column"]), head.index(s["inspection_verdict_column"])
        return {r[ni]: r[vi] for r in table[1:] if len(r) > max(ni, vi) and r[ni]}

    def plan_table(self, sheet: str | None = None) -> list[list]:
        """入稿予定表（sheet を渡せばそのシート）を、書式を当てない値で読む（日付はシリアル値）。無ければ空。"""
        import gspread
        from gspread.utils import ValueRenderOption

        try:
            ws = self._ws(sheet or self.settings["plan_sheet"])
        except gspread.WorksheetNotFound:
            return []
        return ws.get_all_values(value_render_option=ValueRenderOption.unformatted)

    def write_plan_result(self, row: int, text: str, sheet: str | None = None) -> None:
        """入稿予定表（sheet を渡せばそのシート）の「実行結果」列に結果を書く。列が無ければ見出しの右隣に作る。"""
        from gspread.utils import rowcol_to_a1

        ws = self._ws(sheet or self.settings["plan_sheet"])
        head = [h.strip() for h in ws.row_values(1)]
        if "実行結果" in head:
            col = head.index("実行結果") + 1
        else:
            col = len(head) + 1
            ws.update([["実行結果"]], rowcol_to_a1(1, col), value_input_option="RAW")
        ws.update([[text]], rowcol_to_a1(row, col), value_input_option="RAW")

    def write_plan_results(self, rows: list[int], text: str, sheet: str | None = None) -> None:
        """rows の「実行結果」に同じ text をまとめて1回で書く（run_lock の「実行中」の印。読み込みは見出しの1回だけ）。"""
        from gspread.utils import rowcol_to_a1

        if not rows:
            return
        ws = self._ws(sheet or self.settings["plan_sheet"])
        head = [h.strip() for h in ws.row_values(1)]
        if "実行結果" not in head:
            for r in rows:
                self.write_plan_result(r, text, sheet=sheet)
            return
        col = head.index("実行結果") + 1
        ws.batch_update([{"range": rowcol_to_a1(r, col), "values": [[text]]} for r in rows], value_input_option="RAW")

    def append_config_row(self, values: list) -> int:
        """実行設定の最後の予約行の下に1行足し、その行番号を返す。"""
        from .schedule import CONFIG_DATA_START_ROW

        ws = self._ws(self.settings["config_sheet"])
        table = ws.get_all_values()
        last = max([i for i, r in enumerate(table, start=1)
                    if i >= CONFIG_DATA_START_ROW and any(c.strip() for c in r[:6])], default=CONFIG_DATA_START_ROW - 1)
        row = last + 1
        ws.update([values], f"A{row}", value_input_option="USER_ENTERED")
        return row

    def config_table(self) -> list[list]:
        """実行設定シート（書式を当てない値。作成日はシリアル値）。"""
        from gspread.utils import ValueRenderOption

        return self._ws(self.settings["config_sheet"]).get_all_values(
            value_render_option=ValueRenderOption.unformatted)

    def pending_config_rows(self, status_col: int) -> list[int]:
        """実行設定で、予約が入っているのに実行状況が空欄の行（GAS が次に生成する行）の行番号。"""
        from .schedule import CONFIG_DATA_START_ROW

        table = self._ws(self.settings["config_sheet"]).get_all_values()
        return [i for i, r in enumerate(table, start=1)
                if i >= CONFIG_DATA_START_ROW and any(c.strip() for c in r[:6])
                and not (r[status_col - 1].strip() if len(r) >= status_col else "")]

    def config_status(self, row: int, col: int) -> str:
        return (self._ws(self.settings["config_sheet"]).cell(row, col).value or "").strip()

    def sources(self) -> list:
        """原稿の生成用：[(シート名, 値を読む関数)]。中身は必要になったときだけ読む（書式を当てない値）。"""
        from gspread.utils import ValueRenderOption

        sid = self.settings["spreadsheet_id"]
        if sid not in _TITLES:
            _TITLES[sid] = self.book.worksheets()

        def get(ws):
            key = (sid, ws.title)
            if key not in _VALUES:
                _VALUES[key] = ws.get_all_values(value_render_option=ValueRenderOption.unformatted)
            return _VALUES[key]
        pre = self.sheet_prefix
        return [(ws.title[len(pre):], (lambda ws=ws: get(ws))) for ws in _TITLES[sid] if ws.title.startswith(pre)]

    def usage_rows(self, sheet: str) -> list[list]:
        """使用履歴（見出しを除く）。シートが無ければ空。"""
        import gspread
        from gspread.utils import ValueRenderOption

        try:
            values = self._ws(sheet).get_all_values(
                value_render_option=ValueRenderOption.unformatted)
        except gspread.WorksheetNotFound:
            return []
        return values[1:]

    def write_usage(self, sheet: str, rows: list[list]) -> None:
        """使用履歴を書き戻す（GAS の flushUsageCache_ と同じく、2行目から全部書き直す。直近使用日は文字で）。"""
        import gspread

        if self.sheet_prefix:
            raise ValueError("総合土台には使用履歴を書きません（settings.json の usage_log を設定してください）")
        try:
            ws = self._ws(sheet)
        except gspread.WorksheetNotFound:
            ws = self._add_ws(sheet, rows=max(len(rows) + 10, 100), cols=8)
            ws.update([["会社名(アカウント)", "職種番号(カテゴリ)", "職種名", "累計使用回数", "累計原稿数", "直近使用日",
                        "直近生成件数", "直近勤務地件数"]], "A1")
        clean = [[int(v) if isinstance(v, float) and v.is_integer() else v for v in r] for r in rows]
        if clean:
            ws.update(clean, "A2", value_input_option="RAW")

    def table_or_none(self, sheet: str) -> list[list] | None:
        """シートの値（書式を当てない値）。シートが無ければ None。"""
        import gspread
        from gspread.utils import ValueRenderOption

        try:
            ws = self._ws(sheet)
        except gspread.WorksheetNotFound:
            return None
        return ws.get_all_values(value_render_option=ValueRenderOption.unformatted)

    def create_table_sheet(self, sheet: str, rows: list[list], note: list[list] | None = None) -> None:
        """見出し＋行のシートを作る（給与設定シートなど）。note は右側に書く説明。"""
        width = max(len(r) for r in rows)
        ws = self._add_ws(sheet, rows=max(len(rows) + 50, 100), cols=width + 3)
        ws.update(rows, "A1", value_input_option="RAW")
        if note:
            from gspread.utils import rowcol_to_a1
            ws.update(note, rowcol_to_a1(1, width + 2), value_input_option="RAW")
        ws.freeze(rows=1)
        ws.format(f"A1:{chr(ord('A') + width - 1)}1", {"textFormat": {"bold": True}})

    def write_output_sheet(self, name: str, table: list[list]) -> None:
        """生成した原稿を「出力_…」シートとしても残す（GAS で作ったときと同じ見た目にしたいとき）。"""
        ws = self._add_ws(name, rows=len(table) + 1, cols=len(table[0]))
        for i in range(0, len(table), 2000):
            ws.update(table[i:i + 2000], f"A{i + 1}", value_input_option="RAW")

    def write_results(self, rows: list[list[str]]) -> None:
        """AIチェック結果シートを作り直して書き込む。"""
        import gspread

        name = self.settings["result_sheet"]
        try:
            ws = self._ws(name)
            ws.clear()
        except gspread.WorksheetNotFound:
            ws = self._add_ws(name, rows=max(len(rows) + 10, 100), cols=10)
        ws.update(rows, "A1", value_input_option="RAW")


def manuscript_from_csv(path: str) -> Manuscript:
    """テスト用：出力シートを CSV で書き出したものを読む。"""
    with open(path, encoding="utf-8-sig", newline="") as f:
        return Manuscript(Path(path).stem, list(csv.reader(f)))
