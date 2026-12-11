"""スタンバイキーワードの候補（2026-12-09 から）。

入稿予定表の「スタンバイキーワード」が空欄のとき、settings.json の standby_book（スプレッドシートの ID とシート名）の
A列2行目以下から1つ選ぶ。通勤・入寮とも、ツールで作るときも GAS に頼むときも同じ候補。
入稿予定表のプルダウン（gas/plan_sheet_helper.gs）と同じく、前後の＜＞は外す（原稿では「＜職種名＞…・キーワード」の形で入るため）。

ブックを読めないとき・空のときは "" を返し、前と同じ選び方（土台の候補）になる。
"""
import random
import threading

from . import config

_CACHE: dict = {}
_LOCK = threading.Lock()


def clean(v) -> str:
    s = str(v or "").strip()
    if s.startswith("＜"):
        s = s[1:]
    if s.endswith("＞"):
        s = s[:-1]
    return s.strip()


def from_values(values: list[list]) -> list[str]:
    """シートの値（1行目は見出し）から、A列2行目以下の候補（重なりなし・並び順のまま）。"""
    return list(dict.fromkeys(k for k in (clean(r[0] if r else "") for r in values[1:]) if k))


def keywords(settings: dict, log=print) -> list[str]:
    """候補の一覧（同じ実行のあいだは1回だけ読む）。読めなければ []。"""
    cfg = settings.get("standby_book") or {}
    sid, sheet = cfg.get("spreadsheet_id", ""), cfg.get("sheet", "スタンバイタイトル")
    if not sid:
        return []
    with _LOCK:
        if sid not in _CACHE:
            try:
                from .sheet import Spreadsheet
                values = Spreadsheet(dict(settings, spreadsheet_id=sid)).table_or_none(sheet)
                _CACHE[sid] = from_values(values or [])
                if not _CACHE[sid]:
                    log(f"（スタンバイキーワードのブックの「{sheet}」シートに候補がありません。土台の候補から選びます）")
            except Exception as e:
                _CACHE[sid] = []
                log(f"（スタンバイキーワードのブックを読めませんでした：{e}。土台の候補から選びます）")
        return _CACHE[sid]


def pick(settings: dict, rng: random.Random | None = None, log=print) -> str:
    """候補から1つ選ぶ。候補が無ければ ""。"""
    kws = keywords(settings, log=log)
    return (rng or random).choice(kws) if kws else ""
