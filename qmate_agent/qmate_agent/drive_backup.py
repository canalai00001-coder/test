"""入稿した原稿の CSV を、Google ドライブ（共有ドライブ）のフォルダにバックアップする。

settings.json の drive_backup.folder に保存先フォルダの URL（または ID）を入れると動く。空欄なら何もしない。
保存先の中に「年-月」（例 2026-11）のフォルダを作り、その中に CSV をそのままの名前で置く。

- サービスアカウントの鍵には自分の保存容量が無い（0 バイト）。マイドライブのフォルダには置けないので、
  共有ドライブのフォルダにし、鍵のメールアドレスを共有ドライブのメンバー（コンテンツ管理者）に入れる。
- 保存に失敗しても入稿は止めない。失敗は state/drive_backup.json に残り、drive-backup --retry で送り直せる。
"""
import json
import re
import threading
from datetime import datetime
from pathlib import Path

from . import config

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
STATE = "drive_backup.json"
TAKEDOWN_FOLDER = "取り下げた原稿"  # 取り下げた原稿の控え（ZIP）は 保存先/取り下げた原稿/年-月/ に置く
SMALL = 5 * 1024 * 1024  # これより大きいファイルは分けて送る
CHUNK = 32 * 1024 * 1024  # 分けて送るときの1回の大きさ（256KB の倍数）
_LOCK = threading.Lock()


def folder_id(text: str) -> str:
    """フォルダの URL か ID から ID を取り出す。"""
    text = (text or "").strip()
    m = re.search(r"/folders/([\w-]+)", text) or re.search(r"[?&]id=([\w-]+)", text)
    return m.group(1) if m else text


def _session(settings: dict):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    creds = Credentials.from_service_account_file(str(config.ROOT / settings["service_account_file"]),
                                                  scopes=["https://www.googleapis.com/auth/drive"])
    return AuthorizedSession(creds)


def _check(r, what: str):
    if r.status_code >= 400:
        text = r.text
        if "storageQuotaExceeded" in text or "do not have storage quota" in text:
            raise RuntimeError("保存先が共有ドライブではありません（ツールの鍵はマイドライブに保存できません）。"
                               "共有ドライブのフォルダを指定してください")
        if r.status_code == 404:
            raise RuntimeError("保存先のフォルダが見つかりません。フォルダの URL と、ツールの鍵のメールアドレスが"
                               "共有ドライブのメンバーに入っているかを確かめてください")
        raise RuntimeError(f"{what}に失敗しました（{r.status_code}）: {text[:300]}")
    return r.json()


def _subfolder(s, parent: str, name: str) -> str:
    """parent の中の name フォルダの ID（無ければ作る）。"""
    q = f"'{parent}' in parents and name = '{name}' and mimeType = '{FOLDER}' and trashed = false"
    found = _check(s.get(API, params={"q": q, "fields": "files(id)", "supportsAllDrives": "true",
                                      "includeItemsFromAllDrives": "true", "corpora": "allDrives"}),
                   "フォルダの検索")["files"]
    if found:
        return found[0]["id"]
    return _check(s.post(API, params={"supportsAllDrives": "true", "fields": "id"},
                         json={"name": name, "mimeType": FOLDER, "parents": [parent]}), "フォルダの作成")["id"]


def _mime(path: Path) -> str:
    return {".csv": "text/csv", ".zip": "application/zip"}.get(path.suffix.lower(), "application/octet-stream")


def _upload(s, parent: str, path: Path) -> dict:
    """1つのファイルを送る。大きいファイル（取り下げた原稿の ZIP など）は分けて送る。"""
    if path.stat().st_size > SMALL:
        return _upload_resumable(s, parent, path)
    boundary = "qmate_backup_boundary"
    meta = json.dumps({"name": path.name, "parents": [parent]}, ensure_ascii=False)
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
            f"--{boundary}\r\nContent-Type: {_mime(path)}\r\n\r\n").encode("utf-8") + path.read_bytes() \
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    r = s.post(UPLOAD, params={"uploadType": "multipart", "supportsAllDrives": "true", "fields": "id,webViewLink"},
               data=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
    return _check(r, "アップロード")


def _upload_resumable(s, parent: str, path: Path) -> dict:
    """再開可能アップロード（CHUNK ずつ）。途中の応答は 308、最後の1回で 200/201 とファイルの情報が返る。"""
    size = path.stat().st_size
    r = s.post(UPLOAD, params={"uploadType": "resumable", "supportsAllDrives": "true", "fields": "id,webViewLink"},
               json={"name": path.name, "parents": [parent]},
               headers={"X-Upload-Content-Type": _mime(path), "X-Upload-Content-Length": str(size)})
    if r.status_code >= 400:
        _check(r, "アップロードの開始")
    url = r.headers["Location"]
    with open(path, "rb") as f:
        start = 0
        while start < size:
            data = f.read(CHUNK)
            end = start + len(data) - 1
            r = s.put(url, data=data, headers={"Content-Range": f"bytes {start}-{end}/{size}"})
            if r.status_code in (200, 201):
                return r.json()
            if r.status_code != 308:
                _check(r, "アップロード")
                raise RuntimeError(f"アップロードに失敗しました（{r.status_code}）")
            got = r.headers.get("Range")  # 受け取った範囲「bytes=0-N」。足りなければそこから送り直す
            start = int(got.split("-")[1]) + 1 if got else 0
            f.seek(start)
    raise RuntimeError("アップロードが終わりませんでした")


def _record(entries: dict) -> None:
    path = config.STATE_DIR / STATE
    with _LOCK:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.update(entries)
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _target(settings: dict, subfolder: str = "") -> tuple[str, str, str]:
    """（置き場所のフォルダ ID, その中に作るフォルダ名, 設定の項目名）。

    取り下げた原稿は drive_backup.takedown_folder があればそのフォルダの直下（年-月）に、
    無ければ drive_backup.folder の中の「取り下げた原稿」フォルダに置く。"""
    cfg = settings.get("drive_backup") or {}
    if subfolder == TAKEDOWN_FOLDER and folder_id(cfg.get("takedown_folder", "")):
        return folder_id(cfg["takedown_folder"]), "", "takedown_folder"
    return folder_id(cfg.get("folder", "")), subfolder, "folder"


def enabled(settings: dict, subfolder: str = "") -> bool:
    return bool(_target(settings, subfolder)[0])


def backup(paths, settings: dict, log=print, when: datetime | None = None, subfolder: str = "") -> list[str]:
    """ファイルを保存先へ送る。送れたファイルのリンクを返す。失敗しても例外は出さず、記録して知らせる。

    subfolder を渡すと 保存先/subfolder/年-月/ に置く（取り下げた原稿など。_target を参照）。"""
    paths = [Path(p) for p in paths]
    if not paths or not enabled(settings, subfolder):
        return []
    kind = subfolder
    root, subfolder, _ = _target(settings, kind)
    month = (when or datetime.now()).strftime("%Y-%m")
    where = f"{subfolder}/{month}" if subfolder else month
    links, done = [], {}
    try:
        s = _session(settings)
        with _LOCK:  # 同時に動いたときに同じ月のフォルダを2つ作らない
            parent = _subfolder(s, _subfolder(s, root, subfolder) if subfolder else root, month)
        for p in paths:
            f = _upload(s, parent, p)
            links.append(f.get("webViewLink", ""))
            done[str(p)] = {"at": datetime.now().isoformat(timespec="seconds"), "id": f["id"], "folder": where}
        log(f"原稿を Google ドライブに保存しました（{where} フォルダ・{len(paths)}ファイル）")
    except Exception as e:
        for p in paths:
            if str(p) not in done:
                done[str(p)] = {"at": datetime.now().isoformat(timespec="seconds"), "error": str(e),
                                "subfolder": kind}
        log(f"（原稿を Google ドライブに保存できませんでした：{e}。Q-mate の処理はそのまま続けます。"
            "あとで drive-backup --retry で送り直せます）")
    _record(done)
    return links


def retry(settings: dict, log=print) -> tuple[int, int]:
    """送れなかったファイルを、もとの置き場所（取り下げた原稿のフォルダなど）に送り直す。（送れた数, 全体）。"""
    path = config.STATE_DIR / STATE
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    groups = {}
    for p in failed():
        groups.setdefault(data[p].get("subfolder", ""), []).append(p)
    ok = sum(len(backup(ps, settings, log=log, subfolder=sub)) for sub, ps in groups.items())
    return ok, sum(len(ps) for ps in groups.values())


def check_folder(settings: dict, subfolder: str = "") -> str:
    """保存先に届くかを確かめて、フォルダ名を返す（共有ドライブでなければ例外）。"""
    fid, _, key = _target(settings, subfolder)
    if not fid:
        raise RuntimeError(f"settings の drive_backup.{key} に保存先フォルダの URL が入っていません")
    f = _check(_session(settings).get(f"{API}/{fid}", params={"fields": "name,driveId,mimeType",
                                                               "supportsAllDrives": "true"}), "フォルダの確認")
    if f.get("mimeType") != FOLDER:
        raise RuntimeError("指定した URL はフォルダではありません")
    if not f.get("driveId"):
        raise RuntimeError(f"「{f['name']}」はマイドライブのフォルダです。ツールの鍵はマイドライブに保存できないので、"
                           "共有ドライブのフォルダを指定してください")
    return f["name"]


def failed() -> list[str]:
    path = config.STATE_DIR / STATE
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return [k for k, v in data.items() if "error" in v and Path(k).exists()]
