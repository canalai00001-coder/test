"""ヒトマネへの取り込み（にせの管理画面で）。"""
import tempfile
import unittest
from pathlib import Path

from hitomane_agent.uploader import HitomaneUploader
from tests import fake_hitomane

OPTS = {"timeout_ms": 20000, "poll_interval_ms": 10, "import_poll_times": 5}


class TestUploader(unittest.TestCase):
    def setUp(self):
        self.srv, self.st, url = fake_hitomane.start()
        self.addCleanup(self.srv.shutdown)
        self.info = {"login_id": "Minami", "password": "pw", "url": url}
        self.out = Path(tempfile.mkdtemp())
        self.csv = self.out / "up.csv"
        self.csv.write_bytes("募集番号,開始日\r\ntest0001,2026/11/17\r\n".encode("cp932"))

    def up(self, files=None, old_format=False, **opts):
        u = HitomaneUploader(self.info, {**OPTS, **opts}, self.out, log=lambda *a: None)
        return u.upload(files or [self.csv], old_format=old_format)

    def test_total(self):
        self.st.total = 49990
        u = HitomaneUploader(self.info, OPTS, self.out, log=lambda *a: None)
        self.assertEqual(u.total(), 49990)

    def test_success(self):
        results = self.up()
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertTrue(r.ok, r.message)
        self.assertIn("完了", r.row_text)
        self.assertEqual(self.st.imports[0]["file"], self.csv.read_bytes())
        self.assertFalse(self.st.imports[0]["dup"])  # 「上書きせずに取り込む」は外したまま
        self.assertTrue(Path(r.screenshot).exists())

    def test_on_reserve_is_called_before_import(self):
        # 取込予約を押す直前に呼ぶ（募集番号の続きを先に覚えるため）。呼んだ時点ではまだ取り込んでいない
        seen = []
        u = HitomaneUploader(self.info, OPTS, self.out, log=lambda *a: None)
        u.on_reserve = lambda: seen.append(len(self.st.imports))
        self.assertTrue(u.upload([self.csv], register_work=False)[0].ok)
        self.assertEqual(seen, [0])

    def test_old_format(self):
        r = self.up(old_format=True)[0]
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self.st.imports[0]["file"], self.csv.read_bytes())
        self.assertTrue(self.st.imports[0]["old"])  # 旧原稿形式CSV取込（complete）に送った
        self.assertFalse(self.st.imports[0]["dup"])
        self.assertFalse(self.up()[0].ok is False)  # 新フォーマットはこれまでどおり
        self.assertFalse(self.st.imports[1]["old"])

    def test_old_format_company_without_old_import_link(self):
        # 2026-12-07 土・Y Gift：旧原稿形式CSV取込のリンクが無く、「ファイルを取込む」が旧フォーマットの窓
        self.st.old_only = True
        r = self.up(old_format=True)[0]
        self.assertTrue(r.ok, r.message)
        self.assertTrue(self.st.imports[0]["old"])

    def test_unchecks_no_overwrite(self):
        self.st.dup_default = True
        self.assertTrue(self.up()[0].ok)
        self.assertFalse(self.st.imports[0]["dup"])

    def test_error_status(self):
        self.st.import_status = "エラー"
        self.st.import_detail = "3行目：開始日の形式が不正です"
        r = self.up()[0]
        self.assertFalse(r.ok)
        self.assertIn("開始日の形式が不正です", r.row_text)

    def test_error_words_in_detail(self):
        self.st.import_detail = "成功: 0件 エラー: 1件 （8秒）"
        self.assertFalse(self.up()[0].ok)

    def test_success_count_must_match_rows(self):
        # 実物の完了の表示は「成功: 1件 （8秒）」。成功の件数が CSV の件数より少なければ失敗とする
        self.st.import_detail = "成功: 0件 （8秒）"
        r = self.up()[0]
        self.assertFalse(r.ok)
        self.assertIn("1件", r.message)

    def test_real_success_text(self):
        r = self.up()[0]
        self.assertTrue(r.ok, r.message)
        self.assertIn("成功: 1件", r.row_text)

    def test_timeout(self):
        self.st.import_ready_after = -1
        r = self.up(import_poll_times=2)[0]
        self.assertFalse(r.ok)
        self.assertIn("終わりませんでした", r.message)

    def test_several_files_in_order(self):
        second = self.out / "up2.csv"
        second.write_bytes("募集番号,開始日\r\ntest0002,2026/11/17\r\n".encode("cp932"))
        results = self.up([self.csv, second])
        self.assertEqual([r.ok for r in results], [True, True])
        self.assertEqual([i["file"] for i in self.st.imports], [self.csv.read_bytes(), second.read_bytes()])

    def test_stops_after_failed_file(self):
        self.st.import_status = "エラー"
        second = self.out / "up2.csv"
        second.write_bytes(self.csv.read_bytes())
        results = self.up([self.csv, second])
        self.assertEqual(len(results), 1)  # 1つ目が失敗したら、残りは取り込まない
        self.assertEqual(len(self.st.imports), 1)

    # ---- お仕事番号（原稿の前にお仕事情報管理へ取り込む。2026-11-19 の GritMate の失敗から）

    def job_csv(self, branch="GritMate株式会社"):
        f = self.out / "job.csv"
        f.write_bytes(("募集番号,お仕事番号,拠点,開始日\r\n"
                       f"T001,3-261119-1-1-8-1-2-製造(1)-青森県弘前市-GritMate株式会社,{branch},2026/11/19\r\n"
                       f"T002,3-261119-1-1-8-1-2-製造(2)-岐阜県関市-GritMate株式会社,{branch},2026/11/19\r\n"
                       f"T003,3-261119-1-1-8-1-2-製造(2)-岐阜県関市-GritMate株式会社,{branch},2026/11/19\r\n").encode("cp932"))
        return f

    def test_registers_work_numbers_first(self):
        f = self.job_csv()
        results = self.up([f])
        self.assertTrue(results[0].ok, results[0].message)
        self.assertEqual([bool(i.get("work")) for i in self.st.imports], [True, False])
        work = self.st.imports[0]["file"].decode("cp932").split("\r\n")
        self.assertTrue(work[0].startswith('"work_number","m_branch","recruitment_budget"'))
        self.assertEqual(work[0].count(","), 26)  # 実物と同じ27列
        self.assertEqual(work[1], '"3-261119-1-1-8-1-2-製造(1)-青森県弘前市-GritMate株式会社","GritMate株式会社"' + ',""' * 25)
        self.assertEqual(len([x for x in work if x]), 3)  # 同じお仕事番号は1つ
        self.assertEqual(self.st.imports[1]["file"], f.read_bytes())

    def test_work_number_failure_stops_manuscript(self):
        self.st.work_status = "エラー"
        r = self.up([self.job_csv()])[0]
        self.assertFalse(r.ok)
        self.assertIn("お仕事番号の登録で止まりました", r.message)
        self.assertEqual(len(self.st.imports), 1)  # 原稿は取り込んでいない

    def test_work_number_needs_branch(self):
        r = self.up([self.job_csv(branch="")])[0]
        self.assertFalse(r.ok)
        self.assertIn("拠点が空", r.message)
        self.assertEqual(self.st.imports, [])

    def test_no_work_registration(self):
        u = HitomaneUploader(self.info, OPTS, self.out, log=lambda *a: None)
        r = u.upload([self.job_csv()], register_work=False)[0]  # 取り下げ（もとからある原稿）
        self.assertTrue(r.ok, r.message)
        self.assertEqual([bool(i.get("work")) for i in self.st.imports], [False])

    def test_old_format_registers_too(self):
        r = self.up([self.job_csv()], old_format=True)[0]
        self.assertTrue(r.ok, r.message)
        self.assertEqual([(bool(i.get("work")), i["old"]) for i in self.st.imports], [(True, False), (False, True)])

    # ---- 募集番号（numbering.py。ヒトマネの募集番号の検索は前方一致）

    def uploader(self):
        return HitomaneUploader(self.info, OPTS, self.out, log=lambda *a: None)

    def test_last_code(self):
        self.st.codes = ["Bow1", "Bow19234"] + [f"Bow{i}" for i in range(2, 2649) if i != 1923] + ["Bow1923"]
        self.assertEqual(self.uploader().last_code(), ("Bow2648", "Bow"))
        self.assertEqual(self.st.searches[-1], "")  # 終わったら検索の条件を空に戻す

    def test_last_code_none(self):
        self.st.codes = []
        self.assertIsNone(self.uploader().last_code())

    def test_codes_in_use(self):
        self.st.codes = [f"Bow{i}" for i in range(1, 300)]
        up = self.uploader()
        self.assertEqual(up.codes_in_use([f"Bow{i}" for i in range(300, 500)]), [])
        self.assertEqual(up.codes_in_use([f"Bow{i}" for i in range(250, 450)]), ["Bow250"])

    def test_password_not_written(self):
        self.up()
        for f in self.out.rglob("*"):
            if f.suffix in (".txt", ".html"):
                self.assertNotIn("pw=pw", f.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
