"""取り下げた原稿の控え（ZIP）を作って Google ドライブに送るところを確かめる。Q-mate・Google には接続しない。"""
import csv
import io
import json
import tempfile
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from qmate_agent import config, drive_backup, takedown
from tests.test_drive_backup import FakeDrive, Resp
from tests.test_takedown import HEADER, export_file

SETTINGS = {"drive_backup": {"folder": "https://drive.google.com/drive/folders/ROOT"}, "service_account_file": "x"}


def zip_rows(path):
    with zipfile.ZipFile(path) as z:
        (name,) = z.namelist()
        text = z.read(name).decode("utf-8-sig")
    return name, list(csv.reader(io.StringIO(text, newline="")))


class TestFullZip(unittest.TestCase):
    def test_zip_has_taken_down_rows_with_full_content(self):
        out = Path(tempfile.mkdtemp())
        z = out / "取り下げ_A社_取り下げた原稿.zip"
        keep = takedown.row_filter(date(2026, 10, 21), date(2026, 10, 22), keep_memo="2-2-7A-1495")
        keep2 = takedown.row_filter(date(2026, 10, 21), date(2026, 10, 22))
        paths, total = takedown.make_chunks(export_file(10), out, "x", "削除", "終了", keep=keep2, slim=True, full_zip=z)
        name, rows = zip_rows(z)
        self.assertEqual(name, "取り下げ_A社_取り下げた原稿.csv")
        self.assertEqual(rows[0], HEADER)
        self.assertEqual([r[0] for r in rows[1:]], ["uid1", "uid2", "uid6", "uid7"])  # 取り下げた行だけ
        self.assertEqual(rows[1][1:5], ["", "公開", "職種1", "改行を\n含む仕事内容"])  # 中身は取り出したまま
        self.assertEqual(read_first(paths[0]), ["uid1", "削除", "終了", "", "", ""])  # 取り込む方は slim のまま
        self.assertEqual(total, 4)
        # 残すメモに当たる行は控えにも入らない（取り下げないため）
        paths, total = takedown.make_chunks(export_file(10), out, "y", "削除", "終了", keep=keep, full_zip=z)
        self.assertEqual(total, 0)  # 全部の行が残すメモに当たる
        self.assertFalse(z.exists())  # 0件なら控えは作らない


def read_first(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))[1]


class TestTakedownSendsZip(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "STATE_DIR", self.tmp / "state")
        p.start()
        self.addCleanup(p.stop)

    def run_td(self, results, settings):
        sent, backed = [], []

        class Up:
            def __init__(self, *a, **k):
                pass

            def export_template(self, status, out_path, memo="", log=None):
                return export_file(10)

            def upload(self, path, label):
                sent.append(path.name)
                return SimpleNamespace(ok=results.pop(0), message="エラー")
        s = dict(settings, takedown={"update_type": "削除", "status": "終了", "slim_csv": True, "chunk_rows": 2},
                 qmate={}, csv={})
        with mock.patch("qmate_agent.accounts.qmate_config", return_value={}), \
                mock.patch("qmate_agent.uploader.QmateUploader", Up), \
                mock.patch.object(drive_backup, "backup", side_effect=lambda p, *a, **k: backed.append((p, k)) or []):
            try:
                r = takedown.run("A社", s, self.tmp, log=lambda *a: None,
                                 date_from=date(2026, 10, 21), date_to=date(2026, 10, 22))
            except RuntimeError:
                r = None
        return r, sent, backed

    def test_zip_sent_after_all_uploads(self):
        r, sent, backed = self.run_td([True, True], SETTINGS)
        self.assertEqual(len(sent), 2)
        self.assertEqual(len(backed), 1)
        self.assertTrue(backed[0][0][0].endswith("_取り下げた原稿.zip"))
        self.assertEqual(backed[0][1]["subfolder"], "取り下げた原稿")
        self.assertEqual(r["backup"], backed[0][0][0])

    def test_not_sent_when_takedown_failed(self):
        r, sent, backed = self.run_td([True, False], SETTINGS)
        self.assertIsNone(r)
        self.assertEqual(backed, [])

    def test_no_zip_when_backup_off(self):
        r, sent, backed = self.run_td([True, True], {"drive_backup": {"folder": ""}})
        self.assertNotIn("backup", r)
        self.assertEqual(list(self.tmp.rglob("*.zip")), [])


class ResumableDrive(FakeDrive):
    """分けて送るアップロード（308 で続きを求め、最後に 200）。"""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.parts = []

    def post(self, url, params=None, json=None, data=None, headers=None):
        if params and params.get("uploadType") == "resumable":
            self.meta_sent, self.size = json, int(headers["X-Upload-Content-Length"])
            r = Resp({})
            r.headers = {"Location": "https://upload/session"}
            return r
        return super().post(url, params=params, json=json, data=data, headers=headers)

    def put(self, url, data=None, headers=None):
        self.parts.append((headers["Content-Range"], data))
        end = int(headers["Content-Range"].split("-")[1].split("/")[0])
        if end + 1 >= self.size:
            return Resp({"id": "bigfile", "webViewLink": "https://drive/bigfile"})
        r = Resp({}, 308)
        r.headers = {"Range": f"bytes=0-{end}"}
        return r


class TestResumable(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(config, "STATE_DIR", Path(tempfile.mkdtemp()))
        p.start()
        self.addCleanup(p.stop)

    def test_big_file_sent_in_parts_into_takedown_folder(self):
        f = Path(tempfile.mkdtemp()) / "取り下げ_A社_取り下げた原稿.zip"
        f.write_bytes(b"x" * 25)
        drive = ResumableDrive()
        with mock.patch.object(drive_backup, "_session", return_value=drive), \
                mock.patch.object(drive_backup, "SMALL", 10), mock.patch.object(drive_backup, "CHUNK", 10):
            links = drive_backup.backup([f], SETTINGS, log=lambda *a: None, when=datetime(2026, 12, 2),
                                        subfolder=drive_backup.TAKEDOWN_FOLDER)
        self.assertEqual(links, ["https://drive/bigfile"])
        self.assertEqual([p[0] for p in drive.parts], ["bytes 0-9/25", "bytes 10-19/25", "bytes 20-24/25"])
        self.assertEqual(b"".join(p[1] for p in drive.parts), b"x" * 25)
        self.assertEqual(drive.created, [("取り下げた原稿", ["ROOT"]), ("2026-12", ["new_folder"])])

    def test_takedown_folder_setting_is_used_directly(self):
        f = Path(tempfile.mkdtemp()) / "a.zip"
        f.write_bytes(b"zip")
        s = {"drive_backup": {"folder": "", "takedown_folder": "https://drive.google.com/drive/folders/TD?usp=sharing"},
             "service_account_file": "x"}
        self.assertTrue(drive_backup.enabled(s, drive_backup.TAKEDOWN_FOLDER))
        self.assertFalse(drive_backup.enabled(s))  # 入稿した原稿は送らない（folder が空欄）
        drive = FakeDrive()
        with mock.patch.object(drive_backup, "_session", return_value=drive):
            drive_backup.backup([f], s, log=lambda *a: None, when=datetime(2026, 12, 2),
                                subfolder=drive_backup.TAKEDOWN_FOLDER)
        self.assertEqual(drive.created, [("2026-12", ["TD"])])  # 「取り下げた原稿」フォルダは挟まない
        self.assertEqual(len(drive.uploaded), 1)

    def test_retry_goes_back_to_takedown_folder(self):
        f = Path(tempfile.mkdtemp()) / "a.zip"
        f.write_bytes(b"zip")
        with mock.patch.object(drive_backup, "_session", return_value=FakeDrive(upload_error="boom")):
            drive_backup.backup([f], SETTINGS, log=lambda *a: None, subfolder="取り下げた原稿")
        state = json.loads((config.STATE_DIR / "drive_backup.json").read_text(encoding="utf-8"))
        self.assertEqual(state[str(f)]["subfolder"], "取り下げた原稿")
        drive = FakeDrive()
        with mock.patch.object(drive_backup, "_session", return_value=drive):
            self.assertEqual(drive_backup.retry(SETTINGS, log=lambda *a: None), (1, 1))
        self.assertEqual(drive.created[0][0], "取り下げた原稿")
        self.assertEqual(drive_backup.failed(), [])


if __name__ == "__main__":
    unittest.main()
