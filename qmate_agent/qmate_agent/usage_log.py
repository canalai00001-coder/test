"""両ツール（Q-mate・ヒトマネ）共通の使用履歴。

「AI原稿作成/総合使用履歴」ブックの「使用履歴」シート1枚に、使った職種名・仕事内容・勤務地を
1回ごとに1行ずつ足していく（追記だけなので、ほかのPCと同時に書いても消し合わない）。
settings.json の usage_log.spreadsheet_id が空なら使わない（今までどおり土台の使用履歴を使う）。

列：区分・種類・会社・職種・職種名・仕事内容・件数・都道府県・市区町村・日時・記録したPC
- 区分：Q通勤 / Q入寮 / ヒトマネ（ツールで入稿した分。通常・施策で共通に避ける）/
        ヒトマネ通常土台・ヒトマネ施策土台（GAS 時代の土台の使用履歴を移したもの。新しくは書かない）
- 種類：職種名 / 仕事内容 / 勤務地
- 古い土台の「累計」の行は、件数＝累計原稿数・日時＝直近使用日 の1行として移してある

このファイルは qmate_agent と hitomane_agent で同じ中身にしておく（片方を直したら、もう片方にも写す）。
"""
import csv
import io
import json
import urllib.parse
from datetime import datetime
from pathlib import Path

HEAD = ["区分", "種類", "会社", "職種", "職種名・仕事内容", "件数", "都道府県", "市区町村", "日時", "記録したPC"]
SHEET = "使用履歴"
PENDING = "usage_log_pending.json"
CHUNK = 5000

Q_COMMUTE, Q_DORM = "Q通勤", "Q入寮"
H_TOOL, H_NORMAL_BASE, H_SHISAKU_BASE = "ヒトマネ", "ヒトマネ通常土台", "ヒトマネ施策土台"
H_NORMAL = (H_TOOL, H_NORMAL_BASE)     # ヒトマネ通常が避けるもの
H_SHISAKU = (H_TOOL, H_SHISAKU_BASE)   # ヒトマネ施策が避けるもの


def q_area(commute: str) -> str:
    return Q_DORM if commute == "入寮" else Q_COMMUTE


def target(settings: dict) -> tuple[str, str] | None:
    """(スプレッドシートID, シート名)。設定が空なら None（使わない）。"""
    cfg = settings.get("usage_log") or {}
    sid = str(cfg.get("spreadsheet_id") or "").strip()
    return (sid, str(cfg.get("sheet") or SHEET)) if sid else None


def enabled(settings: dict) -> bool:
    return target(settings) is not None


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M")


def make_row(area, kind, company, category, value, count="", pref="", city="", when="", pc="") -> list[str]:
    return [str(x if x is not None else "") for x in
            (area, kind, company, category, value, count, pref, city, when or stamp(), pc)]


def _norm(r) -> list[str]:
    r = ["" if v is None else str(v) for v in r]
    return (r + [""] * len(HEAD))[:len(HEAD)]


# ---------------------------------------------------------------- このパソコンに残した、送れていない行

def _pending_path(state_dir) -> Path:
    return Path(state_dir) / PENDING


def pending(state_dir) -> list[list[str]]:
    p = _pending_path(state_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def _save_pending(state_dir, rows) -> None:
    p = _pending_path(state_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 読む・足す

def _worksheet(client, settings, create: bool):
    import gspread

    sid, name = target(settings)
    book = client.open_by_key(sid)
    try:
        return book.worksheet(name)
    except gspread.WorksheetNotFound:
        if not create:
            return None
        ws = book.add_worksheet(name, rows=1000, cols=len(HEAD))
        ws.update([HEAD], "A1", value_input_option="RAW")
        return ws


def _query(client, sid: str, gid: int, areas) -> list[list[str]]:
    """区分で絞って読む（Google の表の問い合わせ。全部で37万行あっても、要る行だけなら数秒）。"""
    where = " or ".join("A = '" + a.replace("'", "\\'") + "'" for a in areas)
    url = (f"https://docs.google.com/spreadsheets/d/{sid}/gviz/tq?gid={gid}&headers=1&tqx=out:csv&tq="
           + urllib.parse.quote(f"select * where {where}"))
    res = client.http_client.session.get(url, timeout=120)
    res.raise_for_status()
    rows = list(csv.reader(io.StringIO(res.content.decode("utf-8"))))
    if not rows or [c.strip() for c in rows[0][:len(HEAD)]] != HEAD:
        raise ValueError("問い合わせの結果の見出しが違います")
    return [_norm(r) for r in rows[1:]]


def read(client, settings, areas, state_dir, log=print) -> list[list[str]]:
    """区分が areas のどれかの行（このパソコンで送れていない分も入れる）。シートを読めなければ例外。"""
    areas = tuple(areas)
    ws = _worksheet(client, settings, create=False)
    rows = []
    if ws is not None:
        try:
            rows = _query(client, target(settings)[0], ws.id, areas)
        except Exception as e:  # 問い合わせが使えないときは、全部読んで絞る（遅いが同じ結果）
            log(f"（使用履歴を絞って読めなかったので、全部読みます：{e}）")
            rows = [r for r in (_norm(x) for x in ws.get_all_values()[1:]) if r[0] in areas]
    return rows + [r for r in (_norm(x) for x in pending(state_dir)) if r[0] in areas]


def append(client, settings, rows, state_dir, log=print) -> bool:
    """rows と、前に送れなかった分をシートに足す。送れなければ このパソコンに残して False（次に足すときに送る）。"""
    todo = [_norm(r) for r in pending(state_dir)] + [_norm(r) for r in rows]
    if not todo:
        return True
    sent = 0
    try:
        ws = _worksheet(client, settings, create=True)
        for i in range(0, len(todo), CHUNK):
            ws.append_rows(todo[i:i + CHUNK], value_input_option="RAW", insert_data_option="INSERT_ROWS",
                           table_range="A1")
            sent = min(i + CHUNK, len(todo))
    except Exception as e:
        _save_pending(state_dir, todo[sent:])
        log(f"（使用履歴に書けませんでした：{e}。このパソコンに {len(todo) - sent}行 残し、次に書くときに送ります）")
        return False
    _save_pending(state_dir, [])
    return True


# ---------------------------------------------------------------- 今までの形に直す

def title_table(rows) -> list[list[str]]:
    """職種名の行を、土台の「アカウント×職種名_使用履歴」と同じ形
    （会社, 職種番号, 職種名, 使用回数, 原稿数, 直近使用日）にまとめる。直近使用日はいちばん新しい日時。"""
    out, index = [], {}
    for r in rows:
        r = _norm(r)
        if r[1] != "職種名" or not r[2] or not r[4]:
            continue
        key = (r[2], r[3], r[4])
        n = _num(r[5])
        if key not in index:
            index[key] = len(out)
            out.append([r[2], r[3], r[4], 1, n, r[8]])
        else:
            o = out[index[key]]
            o[3] += 1
            o[4] += n
            if r[8] and (not o[5] or r[8] > o[5]):
                o[5] = r[8]
    return [[a, b, c, str(u), str(n), d] for a, b, c, u, n, d in out]


def _num(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0
