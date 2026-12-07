"""ほかのPCと同じ予定表の行を同時に実行しないための「実行中」の印。

ツールを社員のPCに配ると、同じ入稿予定表を何台ものPCが読む。実行済みの記録（state/schedule.json）は
PCごとなので、それだけでは2台が同じ行を流して二重に入稿してしまう。そこで行を実行する前に、
予定表の「実行結果」列を読み直して、

- 「入稿済み」「取り下げ済み」「変更済み」で始まる行は、ほかのPCで実行済みとして飛ばす
- ほかのPCの「実行中（PC名・日時〜）#合言葉」がある行は飛ばす（stale_hours より古い印は、途中で止まった
  ものとして無視する）
- 空いていれば自分の印を書き、少し待って読み直す。同時に書いたPCがあれば、後から書いた方だけが残るので、
  自分の印が残っていたときだけ実行する

実行が終われば、印は結果（入稿済み／失敗など）で上書きされる。
"""
import os
import re
import secrets
import socket
import time
from datetime import datetime, timedelta

DONE_PREFIXES = ("入稿済み", "取り下げ済み", "変更済み")
RUNNING = re.compile(r"^実行中（(?P<who>.+?)・(?P<when>\d{2}/\d{2} \d{2}:\d{2})〜）#(?P<tag>\w+)")
STALE_HOURS = 3


def pc_name(settings: dict) -> str:
    """印に書くPCの名前。settings.local.json の pc_name（無ければWindowsのコンピューター名）。"""
    return str(settings.get("pc_name") or os.environ.get("COMPUTERNAME") or socket.gethostname()).strip()


def _when(text: str, now: datetime) -> datetime:
    """「12/07 10:15」を日時に（年は今年。年をまたいだ印は去年とみなす）。"""
    t = datetime.strptime(f"{now.year}/{text}", "%Y/%m/%d %H:%M")
    return t.replace(year=now.year - 1) if t > now + timedelta(days=1) else t


def _results(book, sheet) -> dict[int, str]:
    """予定表の行番号 → 実行結果。"""
    table = book.plan_table(sheet)
    if not table:
        return {}
    head = [str(h).strip() for h in table[0]]
    if "実行結果" not in head:
        return {}
    col = head.index("実行結果")
    return {i: str(r[col]).strip() if len(r) > col else "" for i, r in enumerate(table, start=1) if i > 1}


def busy(text: str, me: str, now: datetime, force: bool = False, stale_hours: float = STALE_HOURS) -> str:
    """実行結果の文字から、この行を実行してはいけない理由（無ければ空）。"""
    if not force and text.startswith(DONE_PREFIXES):
        return f"実行済みです（{text[:40]}）"
    m = RUNNING.match(text)
    if m:
        try:
            age = now - _when(m["when"], now)
        except ValueError:
            return ""
        if age < timedelta(hours=stale_hours):
            who = "このPCのほかの実行" if m["who"] == me else f"{m['who']} のPC"
            return f"{who}が実行中です（{m['when']}〜）"
    return ""


def _write(book, rows: list[int], text: str, sheet: str | None = None) -> None:
    """rows の実行結果に text を書く。book に write_plan_results があれば1回でまとめて書く。
    （1行ずつだとそのたびに見出しを読み直し、40行で Google の「1分に60回まで」の読み込み上限を超えて止まった。2026-12-07）"""
    if not rows:
        return
    many = getattr(book, "write_plan_results", None)
    if many:
        many(rows, text, sheet=sheet) if sheet else many(rows, text)
        return
    for r in rows:
        book.write_plan_result(r, text, sheet=sheet) if sheet else book.write_plan_result(r, text)


def claim(book, rows: list[int], settings: dict, sheet: str | None = None, force: bool = False,
          now: datetime | None = None, wait: float = 2.0) -> str:
    """rows の行を実行してよいか確かめ、よければ「実行中」の印を書いて "" を返す。だめなら理由を返す。

    force（--force）は「実行済み」を無視するが、ほかのPCが実行中の行は飛ばす（同時に入稿しないため）。"""
    now = now or datetime.now()
    me = pc_name(settings)
    stale = float(settings.get("run_lock", {}).get("stale_hours", STALE_HOURS))
    results = _results(book, sheet)
    for r in rows:
        why = busy(results.get(r, ""), me, now, force, stale)
        if why:
            return why
    tag = secrets.token_hex(3)
    mark = f"実行中（{me}・{now:%m/%d %H:%M}〜）#{tag}"
    _write(book, rows, mark, sheet)
    if wait:
        time.sleep(wait)
    results = _results(book, sheet)
    lost = [r for r in rows if results.get(r, "") != mark]
    if lost:
        # まとめて実行する行の一部だけ取れたときは、自分の印を消して譲る
        _write(book, [r for r in rows if results.get(r, "") == mark], "", sheet)
        return f"ほかのPCが同時に実行を始めました（{results.get(lost[0], '')[:40]}）"
    return ""


def claim_many(book, rows: list[int], settings: dict, sheet: str | None = None, force: bool = False,
               now: datetime | None = None, wait: float = 2.0) -> tuple[list[int], dict[int, str]]:
    """行ごとに claim する（1行ずつ別々に。取れた行だけ実行する）。最初にまとめて印を書いてから一度だけ待つ。
    戻り値は（取れた行, {取れなかった行: 理由}）。"""
    now = now or datetime.now()
    me = pc_name(settings)
    stale = float(settings.get("run_lock", {}).get("stale_hours", STALE_HOURS))
    results = _results(book, sheet)
    skipped = {}
    free = []
    for r in rows:
        why = busy(results.get(r, ""), me, now, force, stale)
        if why:
            skipped[r] = why
        else:
            free.append(r)
    if not free:
        return [], skipped
    mark = f"実行中（{me}・{now:%m/%d %H:%M}〜）#{secrets.token_hex(3)}"
    _write(book, free, mark, sheet)
    if wait:
        time.sleep(wait)
    results = _results(book, sheet)
    got = []
    for r in free:
        if results.get(r, "") == mark:
            got.append(r)
        else:
            skipped[r] = f"ほかのPCが同時に実行を始めました（{results.get(r, '')[:40]}）"
    return got, skipped
