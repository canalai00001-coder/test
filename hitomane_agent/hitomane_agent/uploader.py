"""ヒトマネへの CSV の取り込み（Playwright）。

ログイン → 取込ファイル一覧のいちばん上の行を覚える → 募集管理の「ファイル取込予約」→ ダイアログ（iframe）で
ファイルを選び、「既存原稿と同じ募集番号の原稿を上書きせずに取り込む」は外したまま「ファイル取込予約」→
取込ファイル一覧で、新しくできた行が終わるまで「最新を表示する」を押して待つ。

成功とみなすのは、新しい行のステータスが「完了」で、ステータス・詳細にエラーらしい文言がなく、
詳細の「成功: N件」が CSV の件数と同じときだけ。2026-11-16 に1件取り込んだときの実物の行は
「2026/11/16 16:49:33 | 2026/11/16 16:51:31 | 募集管理（新） | ….csv | 完了 | 成功: 1件 （8秒） | 2026/11/19」
（待っているあいだは「待機中 | 実行までしばらくお待ち下さい」）。エラーのときの表示はまだ見ていない。

旧フォーマット（109列。施策の旧FMT）は「旧原稿形式CSV取込」（rec_recruitment_migrations/old_import）から取り込む。
2026-11-18 の画面調査で、中身は新フォーマットのダイアログと同じ作り（#file_csv・#duplicate_check_term・
a.btn_operation_btn02 の queue_import()。送り先は rec_recruitment_csv_items/complete、format_name は hmgrfrm）。
トップ（menu）の折りたたまれた欄の中のリンクは画面の外にあってマウスでは押せないので、画面の上でクリックを起こして
サイトのダイアログを開く（ページを直接開くと、予約のあとの parent.location.reload() で送信がやり直されるおそれがあるため）。
旧フォーマットを実際に取り込んで結果を見たことはまだない。

原稿の「お仕事番号」は、お仕事情報管理に登録してある番号でないと取り込めない（2026-11-19、GritMate で「お仕事番号が
入力されていません」）。そのため、原稿を取り込む前に、その原稿のお仕事番号と拠点だけの CSV（work_numbers.py）を
お仕事情報管理の「ファイル取込予約」（m_work_managements/subwindow。#file_csv と a.btn_operation_btn02）から取り込み、
取込ファイル一覧で終わるのを待ってから原稿を取り込む。取り下げ（もとからある原稿を入れ直す）では登録しない。
"""
import re
import time
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

from . import numbering, site, work_numbers


def _rows(path: Path) -> int | None:
    """CSV の原稿の数（見出しを除く）。読めなければ None（そのときは件数を照らし合わせない）。"""
    from .csv_export import read_csv
    try:
        return len(read_csv(path.read_bytes(), path.stem).rows)
    except Exception:
        return None


@dataclass
class UploadResult:
    file: str
    ok: bool
    message: str
    row_text: str = ""
    screenshot: str = ""


class HitomaneUploader:
    def __init__(self, info: dict, opts: dict, out_dir: Path, headed: bool = False, log=print):
        """opts は settings の hitomane（timeout_ms・poll_interval_ms・import_poll_times）。"""
        self.info, self.out, self.headed, self.log = info, Path(out_dir), headed, log
        self.timeout_ms = opts.get("timeout_ms", 60000)
        self.poll = opts.get("poll_interval_ms", 5000) / 1000
        self.poll_times = opts.get("import_poll_times", 360)
        # 「ファイル取込予約」を押す直前に呼ぶ（募集番号の続きを先に覚えるため）。押したあとに Timeout で止まっても
        # 予約はヒトマネに残っていることがある（2026-12-21 の土）ので、結果を待たずに進める
        self.on_reserve = None

    def _open(self, p):
        browser = site.launch(p, self.headed)
        page = browser.new_context().new_page()
        page.set_default_timeout(self.timeout_ms)
        site.login(page, self.info)
        return browser, page

    def total(self) -> int | None:
        """募集管理の全件数（「全N件」）。"""
        with sync_playwright() as p:
            browser, page = self._open(p)
            try:
                return self._total(page)
            finally:
                browser.close()

    def account(self) -> dict:
        """入稿の前に見るもの：{"total": 募集管理の全件数, "branches": 会社の拠点の一覧}（1回のログインで読む）。"""
        with sync_playwright() as p:
            browser, page = self._open(p)
            try:
                return {"total": self._total(page), "branches": site.branches(page, self.info)}
            finally:
                browser.close()

    # ---- 募集番号（numbering.py。2026-12-01）

    _FETCH = """async (url) => {
      const r = await fetch(url, {headers: {'X-Requested-With': 'XMLHttpRequest'}, credentials: 'same-origin'});
      return await r.text();
    }"""
    _CODE = """async (url) => {
      const r = await fetch(url, {credentials: 'same-origin'});
      const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
      const el = doc.querySelector('#recruitment_medium_code');
      return el ? el.value : '';
    }"""

    def _search(self, page: Page, word: str) -> tuple[int, list[str]]:
        """募集管理を募集番号で検索（画面の検索と同じ送り先を直接呼ぶ）。(件数, edit の番号, 原稿のリンク)。"""
        from urllib.parse import quote
        url = site.url(self.info, "rec_recruitments/update_table") + f"?escape=false&search={quote(word)}&search_recruitments=code"
        text = page.evaluate(self._FETCH, url)
        m = re.search(r"全([\d,]+)件", text)
        count = int(m.group(1).replace(",", "")) if m else 0
        ids = list(dict.fromkeys(re.findall(r"rec_recruitments/edit/(\w+)", text)))
        return count, ids

    def _read_codes(self, page: Page, ids: list[str]) -> list[str]:
        return [page.evaluate(self._CODE, site.url(self.info, f"rec_recruitments/edit/{i}")) for i in ids]

    def _searcher(self, page: Page):
        def search(word):
            count, ids = self._search(page, word)
            if count and count <= numbering.READ_LIMIT:
                return count, self._read_codes(page, ids[:numbering.READ_LIMIT])
            return count, None
        return search

    def _clear_search(self, page: Page) -> None:
        try:  # 検索の条件が担当者の画面に残らないように、空で検索し直しておく
            page.evaluate(self._FETCH, site.url(self.info, "rec_recruitments/update_table") + "?escape=false&search=&search_recruitments=")
        except Exception:
            pass

    def last_code(self, stem: str | None = None) -> tuple[str, str] | None:
        """ヒトマネにある最後の募集番号と、その文字の部分。stem が無ければ、一覧の原稿の募集番号でいちばん多い文字の部分を使う。"""
        with sync_playwright() as p:
            browser, page = self._open(p)
            try:
                page.goto(site.url(self.info, "rec_recruitments"))
                if not stem:
                    _, ids = self._search(page, "")
                    stems = {}
                    for c in self._read_codes(page, ids[:10]):
                        try:
                            s, digits = numbering.split(c)
                        except numbering.NumberingError:
                            continue
                        if not digits.startswith("0"):
                            stems[s] = stems.get(s, 0) + 1
                    if not stems:
                        return None
                    stem = max(stems, key=stems.get)
                last = numbering.find_last(stem, lambda w: self._search(page, w)[0])
                return (f"{stem}{last}", stem) if last is not None else None
            finally:
                self._clear_search(page)
                browser.close()

    def codes_in_use(self, codes: list[str]) -> list[str]:
        """codes のうち、ヒトマネにすでにある募集番号（例を最大5つ。無ければ空）。"""
        with sync_playwright() as p:
            browser, page = self._open(p)
            try:
                page.goto(site.url(self.info, "rec_recruitments"))
                return numbering.in_use(codes, self._searcher(page))
            finally:
                self._clear_search(page)
                browser.close()

    def _total(self, page: Page) -> int | None:
        page.goto(site.url(self.info, "rec_recruitments"))
        page.wait_for_load_state("networkidle")
        return site.count(page)

    def upload(self, files: list[Path], old_format: bool = False, register_work: bool = True) -> list[UploadResult]:
        """files を順に取り込む。1つ失敗したら、残りは取り込まない。old_format なら旧原稿形式CSV取込から。
        register_work なら、それぞれの原稿の前にお仕事番号をお仕事情報管理へ取り込む（失敗したら原稿は取り込まない）。"""
        self.out.mkdir(parents=True, exist_ok=True)
        results = []
        with sync_playwright() as p:
            browser, page = self._open(p)
            try:
                for f in files:
                    r = self._work(page, Path(f)) if register_work else None
                    if r is None or r.ok:
                        if r is not None:
                            self.log(f"○ お仕事番号の登録：{r.message}")
                        r = self._one(page, Path(f), old_format)
                    results.append(r)
                    self.log(f"{'○' if r.ok else '×'} {Path(f).name}：{r.message}")
                    if not r.ok:
                        break
            finally:
                browser.close()
        return results

    def _shot(self, page: Page, name: str) -> str:
        path = self.out / f"{name}.png"
        try:
            page.screenshot(path=str(path), full_page=True)
        except Exception:
            return ""
        return str(path)

    def _one(self, page: Page, path: Path, old_format: bool = False) -> UploadResult:
        label = path.stem
        try:
            page.goto(site.url(self.info, "csv_import_queues"))
            page.wait_for_load_state("networkidle")
            before = site.top_key(page)

            if old_format:
                page.goto(site.url(self.info, "menu"))
                page.wait_for_load_state("networkidle")
                site.open_old_import(page)
                frame = self._dialog(page, "old_import")
            else:
                page.goto(site.url(self.info, "rec_recruitments"))
                page.wait_for_load_state("networkidle")
                page.locator("a[href*='select_new_format']").first.click()
                frame = self._dialog(page)
            frame.locator("#file_csv").set_input_files(str(path))
            box = frame.locator("#duplicate_check_term")
            if box.count() and box.is_checked():
                box.uncheck()  # 同じ募集番号は上書きする（チェックを付けると「_連番」付きの別の原稿になる）
            messages = []

            def answer(d):  # 「ファイル取込予約」の確認ダイアログだけ OK で進める
                messages.append(d.message)
                d.accept()
            page.on("dialog", answer)
            try:
                if self.on_reserve:
                    self.on_reserve()
                frame.locator("a.btn_operation_btn02").first.click()
                page.wait_for_timeout(2000)
                page.wait_for_load_state("networkidle")
            finally:
                page.remove_listener("dialog", answer)
            # 予約するとダイアログが閉じて募集管理が読み込み直される（iframe はもうないので、中身は読まない）
            self._shot(page, f"{label}_取込予約")
            (self.out / f"{label}_取込予約.txt").write_text("確認ダイアログ: " + " / ".join(messages), encoding="utf-8")
        except Exception as e:
            return UploadResult(path.name, False, f"取込予約の操作中にエラー: {e}", "", self._shot(page, f"{label}_取込予約_エラー"))
        return self._wait(page, path, before, _rows(path))

    def _work(self, page: Page, path: Path) -> UploadResult | None:
        """原稿のお仕事番号を、お仕事情報管理に取り込む。お仕事番号の列が無い・空のときは None（何もしない）。"""
        from .csv_export import read_csv
        try:
            items = work_numbers.pairs(read_csv(path.read_bytes(), path.stem))
        except Exception as e:
            return UploadResult(path.name, False, f"お仕事番号を読めませんでした: {e}")
        if not items:
            return None
        why = work_numbers.problem(items)
        if why:
            return UploadResult(path.name, False, why)
        work = self.out / f"{path.stem}_お仕事番号.csv"
        work.write_bytes(work_numbers.to_csv_bytes(items))
        label = work.stem
        try:
            page.goto(site.url(self.info, "csv_import_queues"))
            page.wait_for_load_state("networkidle")
            before = site.top_key(page)
            frame = self._open_work_dialog(page)
            frame.locator("#file_csv").set_input_files(str(work))
            messages = []

            def answer(d):
                messages.append(d.message)
                d.accept()
            page.on("dialog", answer)
            try:
                frame.locator("a.btn_operation_btn02").first.click()
                page.wait_for_timeout(2000)
                page.wait_for_load_state("networkidle")
            finally:
                page.remove_listener("dialog", answer)
            self._shot(page, f"{label}_取込予約")
            (self.out / f"{label}_取込予約.txt").write_text("確認ダイアログ: " + " / ".join(messages), encoding="utf-8")
        except Exception as e:
            r = UploadResult(work.name, False, f"お仕事番号の取込予約の操作中にエラー: {e}", "", self._shot(page, f"{label}_取込予約_エラー"))
            self.log(f"× {work.name}：{r.message}")
            return r
        r = self._wait(page, work, before, len(items))
        if not r.ok:
            self.log(f"× {work.name}：{r.message}")
            r.message = "お仕事番号の登録で止まりました（原稿は取り込んでいません）：" + r.message
        return r

    def _open_work_dialog(self, page: Page):
        """お仕事情報管理を開いて「ファイル取込予約」を押し、取込ダイアログを返す。
        押しても窓が開かないことがあった（2026-12-07 Y Gift。次の行では開いた）ので、開かなければ画面を開き直して1回だけ押し直す。"""
        for attempt in range(2):
            page.goto(site.url(self.info, "m_work_managements"))
            page.wait_for_load_state("networkidle")
            site.hide_notice(page)
            page.locator("a[onclick*='m_work_managements/subwindow']").first.click()
            try:
                return self._work_dialog(page)
            except RuntimeError:
                if attempt:
                    raise
                self.log("お仕事情報管理の取込ダイアログが開かなかったので、開き直します")

    def _work_dialog(self, page: Page):
        """お仕事情報管理の取込ダイアログ（iframe。form[name=csvimport] の送り先が m_work_managements のもの）。"""
        deadline = time.time() + self.timeout_ms / 1000
        while time.time() < deadline:
            for f in page.frames:
                if "m_work_managements/subwindow" not in f.url:
                    continue
                try:
                    form = f.locator("form[name=csvimport]")
                    action = form.first.get_attribute("action") if form.count() else ""
                    if "m_work_managements" in (action or "") and f.locator("#file_csv").count():
                        return f
                except Exception:
                    pass
            page.wait_for_timeout(300)
        raise RuntimeError("お仕事情報管理の取込ダイアログが開きませんでした")

    def _dialog(self, page: Page, key: str = "select_new_format"):
        """取込ダイアログの中身（iframe。URL に key が入っているもの）。"""
        deadline = time.time() + self.timeout_ms / 1000
        while time.time() < deadline:
            frame = next((f for f in page.frames if key in f.url), None)
            if key == "old_import":  # 旧原稿形式は iframe の URL が old_import のままとは限らない。フォームの種類で探す
                frame = site.dialog_frame(page, "hmgrfrm")
            if frame is not None:
                frame.wait_for_load_state()
                frame.locator("#file_csv").wait_for(state="attached")
                want = "hmgrfrm" if key == "old_import" else "newhmgrfrm"
                box = frame.locator("input[name=format_name]")
                got = box.first.get_attribute("value") if box.count() else ""
                if got != want:  # 旧と新のフォームを取り違えない（2026-11-18 の画面調査：旧 hmgrfrm・新 newhmgrfrm）
                    raise RuntimeError(f"取込ダイアログの種類が違います（{got or '不明'}。{want} のはず）")
                return frame
            page.wait_for_timeout(300)
        raise RuntimeError("取込ダイアログが開きませんでした")

    def _wait(self, page: Page, path: Path, before: str, rows: int | None) -> UploadResult:
        label = path.stem
        started = time.time()
        page.goto(site.url(self.info, "csv_import_queues"))
        page.wait_for_load_state("networkidle")
        text = ""
        for i in range(self.poll_times + 1):
            row = site.top_row(page)
            if row.count() and site.top_key(page) != before:
                cells = [c.strip() for c in row.locator("td").all_inner_texts()]
                text = " | ".join(cells)
                # 列：リクエスト日時・取込完了日時・データ種別・取込ファイル・ステータス・詳細・削除予定日
                status, detail = (cells[4], cells[5]) if len(cells) >= 6 else (text, text)
                if not any(w in status for w in site.PENDING):
                    shot = self._shot(page, f"{label}_取込結果")
                    (self.out / f"{label}_取込結果.txt").write_text(text, encoding="utf-8")
                    if "完了" not in status or site.ERROR_WORDS.search(status + " " + detail):
                        return UploadResult(path.name, False, f"取り込みが「{status}」で終わりました。詳細を確かめてください",
                                            text, shot)
                    # 実物の完了の詳細は「成功: 1件 （8秒）」（2026-11-16）。成功の件数が CSV の件数と合うときだけ成功
                    m = re.search(r"成功\s*[:：]\s*([\d,]+)\s*件", detail)
                    done = int(m.group(1).replace(",", "")) if m else None
                    if rows is not None and done != rows:
                        return UploadResult(path.name, False, f"CSV は {rows}件ですが、成功は "
                                            f"{'?' if done is None else done}件でした。取込ファイル一覧の詳細を確かめてください",
                                            text, shot)
                    return UploadResult(path.name, True, f"取り込みが終わりました（{status}・{detail}）", text, shot)
            if i == self.poll_times:
                break
            if i % 6 == 5:
                self.log(f"  取込ファイル一覧で結果を待っています（{(time.time() - started) / 60:.0f}分）")
            time.sleep(self.poll)
            site.refresh(page)
        shot = self._shot(page, f"{label}_取込結果")
        return UploadResult(path.name, False, f"{(time.time() - started) / 60:.0f}分待っても取り込みが終わりませんでした"
                                              "（取込ファイル一覧で結果を確かめてください）", text, shot)
