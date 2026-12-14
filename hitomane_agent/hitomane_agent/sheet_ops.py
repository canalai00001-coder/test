"""「ヒトマネ_取り下げ予定表」と「ヒトマネ_ステータス変更」のシート（Q-mate の Q-mate_取り下げ予定表・
Q-mate_ステータス変更 と同じ形）。行を読む・シートを作る・実行済みを覚える。実行は __main__.cmd_sheet_ops。

- 取り下げ予定表：実行日に、その会社の掲載開始日が期間内の掲載中の原稿を取り下げる（takedown.rewrite と同じ。
  開始日・終了日を2年前・非掲載）。「残すメモ」の文字をメモに含む原稿は残す。
- ステータス変更：実行日に、メモに指定の文字を含む原稿のステータスを「掲載」か「非掲載」に変える
  （takedown.rewrite_status。取り下げと違って日付は2年前にしないので、あとで掲載に戻せる）。
"""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime

from . import config
from .plan import header_name, parse_date

TAKEDOWN_SHEET = "ヒトマネ_取り下げ予定表"
STATUS_SHEET = "ヒトマネ_ステータス変更"
STATUSES = ("掲載", "非掲載")

TAKEDOWN_HEADERS = ["実行日", "会社", "掲載開始日から", "掲載開始日まで",
                    "残すメモ\n(メモにこの文字を含む原稿は残す・改行か「、」区切り)", "実行結果", "メモ"]
STATUS_HEADERS = ["実行日", "会社", "メモに含む文字\n(改行か「、」区切り・どれかを含む原稿)", "変更後ステータス",
                  "掲載開始日から\n(空欄=すべて)", "掲載開始日まで\n(空欄=すべて)", "実行結果", "メモ"]


def configure(settings: dict) -> None:
    """シート名を settings.json の takedown_sheet / status_sheet にする。"""
    global TAKEDOWN_SHEET, STATUS_SHEET
    TAKEDOWN_SHEET = str(settings.get("takedown_sheet") or TAKEDOWN_SHEET)
    STATUS_SHEET = str(settings.get("status_sheet") or STATUS_SHEET)


def split_memos(s: str) -> tuple[str, ...]:
    """「a、b」や改行区切りを分ける（空は除く・順番はそのまま・重複は1つに）。"""
    out = []
    for p in re.split(r"[\n、，,]", str(s or "")):
        p = p.strip()
        if p and p not in out:
            out.append(p)
    return tuple(out)


def _f(d: date | None) -> str:
    return d.isoformat() if d else ""


@dataclass
class TakedownRow:
    row: int
    run_date: date | None
    company: str
    start_from: date | None
    start_to: date | None
    keep: tuple[str, ...] = ()
    result: str = ""

    @property
    def key(self) -> str:
        return "|".join(["取り下げ", str(self.row), _f(self.run_date), self.company, _f(self.start_from),
                         _f(self.start_to), "、".join(self.keep)])

    def problem(self) -> str | None:
        if not (self.start_from and self.start_to):
            return "「掲載開始日から」「掲載開始日まで」を 2026/10/01 の形で入れてください"
        if self.start_from > self.start_to:
            return "掲載開始日の「から」が「まで」より後です"
        return None


@dataclass
class StatusRow:
    row: int
    run_date: date | None
    company: str
    memos: tuple[str, ...]
    to_status: str
    start_from: date | None = None
    start_to: date | None = None
    result: str = ""

    @property
    def key(self) -> str:
        return "|".join(["ステータス変更", str(self.row), _f(self.run_date), self.company, "、".join(self.memos),
                         self.to_status, _f(self.start_from), _f(self.start_to)])

    def problem(self) -> str | None:
        if not self.memos:
            return "「メモに含む文字」を入れてください（全部の原稿を変えないよう、空欄では動かしません）"
        if self.to_status not in STATUSES:
            return "「変更後ステータス」は「掲載」か「非掲載」にしてください"
        if self.start_from and self.start_to and self.start_from > self.start_to:
            return "掲載開始日の「から」が「まで」より後です"
        return None


def _columns(table: list[list], need: tuple[str, ...]) -> dict | None:
    if not table:
        return None
    head = [header_name(h) for h in table[0]]
    if any(n not in head for n in need):
        return None
    return {n: i for i, n in enumerate(head) if n}


def read_takedown_plan(table: list[list], today: date) -> list[TakedownRow]:
    """取り下げ予定表（1行目が見出し）から、会社が入っている行を読む。"""
    col = _columns(table, ("実行日", "会社"))
    if col is None:
        return []
    rows = []
    for i, r in enumerate(table[1:], start=2):
        raw = lambda n: r[col[n]] if n in col and col[n] < len(r) else ""
        company = str(raw("会社")).strip()
        if not company:
            continue
        d = lambda n: parse_date(raw(n), today) if str(raw(n)).strip() else None
        rows.append(TakedownRow(i, d("実行日"), company, d("掲載開始日から"), d("掲載開始日まで"),
                                split_memos(raw("残すメモ")), str(raw("実行結果")).strip()))
    return rows


def read_status_plan(table: list[list], today: date) -> list[StatusRow]:
    """ステータス変更シート（1行目が見出し）から、会社が入っている行を読む。"""
    col = _columns(table, ("実行日", "会社"))
    if col is None:
        return []
    rows = []
    for i, r in enumerate(table[1:], start=2):
        raw = lambda n: r[col[n]] if n in col and col[n] < len(r) else ""
        company = str(raw("会社")).strip()
        if not company:
            continue
        d = lambda n: parse_date(raw(n), today) if str(raw(n)).strip() else None
        rows.append(StatusRow(i, d("実行日"), company, split_memos(raw("メモに含む文字")),
                              str(raw("変更後ステータス")).strip(), d("掲載開始日から"), d("掲載開始日まで"),
                              str(raw("実行結果")).strip()))
    return rows


# ---------------------------------------------------------------- シートの読み書き

class SheetBook:
    """run_lock が使う形（plan_table / write_plan_result(s)）で、1枚のシートを読み書きする。"""

    def __init__(self, book, sheet: str):
        self.book, self.sheet = book, sheet

    def plan_table(self, sheet=None):
        return self.book.worksheet(self.sheet).get_all_values()

    def write_plan_results(self, rows, text, sheet=None):
        from gspread.utils import rowcol_to_a1

        from .plan import _retry

        def go():
            ws = self.book.worksheet(self.sheet)
            head = [header_name(h) for h in ws.row_values(1)]
            if "実行結果" in head and rows:
                c = head.index("実行結果") + 1
                ws.batch_update([{"range": rowcol_to_a1(r, c), "values": [[text]]} for r in rows])
        _retry(go)

    def write_plan_result(self, row, text, sheet=None):
        self.write_plan_results([row], text)


def setup_sheets(book) -> list[str]:
    """2枚のシートが無ければ作り、見出しを入れる（あれば足りない見出しだけ右に足す。入っている行は消さない）。
    変更後ステータスには「掲載／非掲載」のプルダウンを付ける。"""
    import gspread

    done = []
    for name, headers in ((TAKEDOWN_SHEET, TAKEDOWN_HEADERS), (STATUS_SHEET, STATUS_HEADERS)):
        try:
            ws = book.worksheet(name)
            now = [header_name(h) for h in ws.row_values(1)]
            add = [h for h in headers if header_name(h) not in now]
            if add:
                start = len([h for h in ws.row_values(1)]) + 1
                if ws.col_count < start + len(add) - 1:
                    ws.add_cols(start + len(add) - 1 - ws.col_count)
                ws.update([add], f"{_a1(1, start)}:{_a1(1, start + len(add) - 1)}")
                done.append(f"「{name}」に見出し {len(add)}個を足しました")
            else:
                done.append(f"「{name}」はそろっています")
        except gspread.WorksheetNotFound:
            ws = book.add_worksheet(name, rows=200, cols=len(headers))
            ws.update([headers], f"A1:{_a1(1, len(headers))}")
            ws.freeze(rows=1)
            ws.format(f"A1:{_a1(1, len(headers))}", {"textFormat": {"bold": True}, "wrapStrategy": "WRAP",
                                                      "backgroundColor": {"red": 0.85, "green": 0.92, "blue": 0.83}})
            done.append(f"「{name}」を作りました")
        if name == STATUS_SHEET:
            head = [header_name(h) for h in ws.row_values(1)]
            c = head.index("変更後ステータス")
            book.batch_update({"requests": [{"setDataValidation": {
                "range": {"sheetId": ws.id, "startRowIndex": 1, "endRowIndex": ws.row_count,
                          "startColumnIndex": c, "endColumnIndex": c + 1},
                "rule": {"condition": {"type": "ONE_OF_LIST",
                                       "values": [{"userEnteredValue": s} for s in STATUSES]},
                         "showCustomUi": True, "strict": True}}}]})
    return done


def _a1(row: int, col: int) -> str:
    from gspread.utils import rowcol_to_a1
    return rowcol_to_a1(row, col)


# ---------------------------------------------------------------- 実行済みの記録（このPC）

def _path():
    return config.STATE_DIR / "sheet_ops.json"


def done() -> dict:
    p = _path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def mark_done(key: str, row: int, text: str) -> None:
    d = done()
    d[key] = {"row": row, "result": text, "finished_at": datetime.now().isoformat(timespec="seconds")}
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
