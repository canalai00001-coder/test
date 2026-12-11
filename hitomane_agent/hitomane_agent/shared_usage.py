"""ツールで入稿した職種名・仕事内容・勤務地の記録を、ほかのPCと共有する。

前は「このパソコンの記録（state/usage_local.json）」だけに残していたので、ツールを社員のPCに配ると、
別のPCで入稿した職種名や仕事内容を避けられなかった。そこで、入稿予定表と同じスプレッドシート
（settings.json の spreadsheet_id）の「ツール使用履歴」シートに1行ずつ足し（追記だけなので、同時に書いても
消し合わない）、作るときは全員分を読んで避ける。

- シートに書けなかった分は state/usage_pending.json に残し、次に書くときにまとめて送る
- シートを読めないときは、このパソコンの記録（usage_local.json と送れていない分）だけで避ける（今までどおり）
- 初めて動いたときに、このパソコンの今までの記録（usage_local.json）もシートへ送る（1回だけ）

settings.json の usage_log.spreadsheet_id があるときは、「ツール使用履歴」ではなく、Q-mate と共通の
「総合使用履歴」の「使用履歴」シート（usage_log.py）に区分「ヒトマネ」で書き、そこから読む。
このときは GAS 時代の土台の使用履歴も移してある（区分「ヒトマネ通常土台」「ヒトマネ施策土台」）ので、土台の使用履歴は読まない。
"""
import json
from datetime import datetime

from . import config, usage_log

SHEET = "ツール使用履歴"
HEAD = ["種類", "会社", "職種", "職種名・仕事内容", "件数", "都道府県", "市区町村", "日時", "記録したPC"]
PENDING = "usage_pending.json"
MIGRATED = "usage_shared.json"
CHUNK = 5000


def _load(name):
    p = config.STATE_DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _save(name, data) -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (config.STATE_DIR / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def pc_name(settings: dict) -> str:
    from .run_lock import pc_name as name
    return name(settings)


def rows_from_data(data: dict, who: str) -> list[list[str]]:
    """usage_local.json と同じ形（titles / contents / locations）を、シートの行にする。"""
    rows = []
    for comp, cat, title, _, n, stamp in data.get("titles", []):
        rows.append(["職種名", comp, cat, title, str(n), "", "", stamp, who])
    stamp_now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for comp, cat, content in dict.fromkeys(tuple(c) for c in data.get("contents", [])):  # 同じ内容は1行に
        rows.append(["仕事内容", comp, cat, content, "", "", "", stamp_now, who])
    for comp, cat, pref, city, title, stamp in data.get("locations", []):
        rows.append(["勤務地", comp, cat, title, "", pref, city, stamp, who])
    return rows


def data_from_rows(rows: list[list]) -> dict:
    """シートの行を、usage_local.json と同じ形（titles / contents / locations）に戻す。"""
    data = {"titles": [], "contents": [], "locations": []}
    for r in rows:
        r = [str(x) for x in r] + [""] * (len(HEAD) - len(r))
        kind, comp, cat, value, n, pref, city, stamp = r[:8]
        if not comp or not value:
            continue
        if kind == "職種名":
            data["titles"].append([comp, cat, value, "1", n or "0", stamp])
        elif kind == "仕事内容":
            data["contents"].append([comp, cat, value])
        elif kind == "勤務地":
            data["locations"].append([comp, cat, pref, city, value, stamp])
    return data


def _worksheet(create: bool):
    """共有シート（無ければ create のとき作る）。"""
    import gspread

    settings = config.load("settings.json")
    gc = config.gspread_client(config.ROOT / settings["service_account_file"])
    book = gc.open_by_key(settings["spreadsheet_id"])
    try:
        return book.worksheet(SHEET)
    except gspread.WorksheetNotFound:
        if not create:
            return None
        ws = book.add_worksheet(SHEET, rows=1000, cols=len(HEAD))
        ws.update([HEAD], "A1", value_input_option="RAW")
        return ws


def _client(settings: dict):
    return config.gspread_client(config.ROOT / settings["service_account_file"])


def _send_unified(rows: list[list[str]], settings: dict, log=print) -> bool:
    """共通の使用履歴に区分「ヒトマネ」で足す（「ツール使用履歴」に送れていなかった分もいっしょに送る）。"""
    old = _load(PENDING) or []
    todo = [[usage_log.H_TOOL] + list(r) for r in old + list(rows)]
    if old:
        _save(PENDING, [])
    try:
        client = _client(settings)
    except Exception as e:
        usage_log._save_pending(config.STATE_DIR, usage_log.pending(config.STATE_DIR) + todo)
        log(f"（使用履歴に書けませんでした：{e}。このパソコンに残し、次に書くときに送ります）")
        return False
    return usage_log.append(client, settings, todo, config.STATE_DIR, log=log)


def send(rows: list[list[str]], log=print, settings: dict | None = None) -> bool:
    """rows と、前に送れなかった分をシートに足す。送れなければ usage_pending.json に残して False。"""
    settings = settings or config.load("settings.json")
    if usage_log.enabled(settings):
        return _send_unified(rows, settings, log=log)
    pending = (_load(PENDING) or []) + rows
    if not pending:
        return True
    sent = 0
    try:
        ws = _worksheet(create=True)
        for i in range(0, len(pending), CHUNK):  # 1回に送る量を抑える（今までの記録を移すときは数万行になる）
            ws.append_rows(pending[i:i + CHUNK], value_input_option="RAW")
            sent = i + CHUNK
    except Exception as e:
        pending = pending[sent:]  # 送れた分は残さない
        _save(PENDING, pending)
        log(f"（使った職種名・仕事内容をスプレッドシートの「{SHEET}」に書けませんでした：{e}。"
            f"このパソコンに {len(pending)}行 残し、次に入稿したときに送ります）")
        return False
    _save(PENDING, [])
    return True


def record(meta_data: dict, settings: dict, log=print) -> bool:
    """入稿した分（usage_local.json と同じ形の dict）をシートに足す。"""
    return send(rows_from_data(meta_data, pc_name(settings)), log=log, settings=settings)


def migrate(settings: dict, log=print) -> None:
    """このパソコンの今までの記録（usage_local.json）を、1回だけシートへ送る。"""
    if (_load(MIGRATED) or {}).get("migrated_at"):
        return
    local = _load("usage_local.json") or {}
    rows = rows_from_data(local, pc_name(settings))
    if rows:
        send(rows, log=log, settings=settings)  # 送れなかった分は pending に残り、次に送るので、移したことにしてよい
    _save(MIGRATED, {"migrated_at": datetime.now().isoformat(timespec="seconds"), "rows": len(rows)})
    if rows:
        log(f"このパソコンの今までの使用記録 {len(rows)}行 を「{SHEET}」シートに移しました")


def load(settings: dict | None = None, log=print, areas=usage_log.H_NORMAL + usage_log.H_SHISAKU) -> dict:
    """全員分の記録（シート＋このパソコンで送れていない分）。シートを読めなければこのパソコンの記録だけ。
    共通の使用履歴を使うときは areas（区分）の行を読む。読めなければ例外（土台の使用履歴も読まないので、
    このパソコンの記録だけでは避けきれない。作るのを止める）。"""
    settings = settings or config.load("settings.json")
    if usage_log.enabled(settings):
        migrate(settings, log=log)
        try:
            rows = usage_log.read(_client(settings), settings, areas, config.STATE_DIR, log=log)
        except Exception as e:
            raise RuntimeError(f"使用履歴（総合使用履歴）を読めませんでした：{e}。"
                               "使った職種名・仕事内容を避けられないので、作るのをやめました。少し待ってからやり直してください") from e
        old = [[usage_log.H_TOOL] + list(r) for r in (_load(PENDING) or [])]
        return data_from_rows([r[1:] for r in rows + old])
    try:
        migrate(settings, log=log)
        ws = _worksheet(create=False)
        rows = ws.get_all_values()[1:] if ws else []
        data = data_from_rows(rows + (_load(PENDING) or []))
    except Exception as e:
        log(f"（「{SHEET}」シートを読めませんでした：{e}。このパソコンの記録だけで、使った職種名・仕事内容を避けます）")
        local = _load("usage_local.json") or {}  # このパソコンで入稿した分（送れていない分もここに入っている）
        data = {k: list(local.get(k, [])) for k in ("titles", "contents", "locations")}
    return data
