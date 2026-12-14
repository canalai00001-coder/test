"""入稿予定表の行から、原稿の生成・チェック・入稿までを1回で行う。

入稿予定表の1行 → 実行設定に予約行を追加 → GAS（ウェブアプリ）に生成を頼む
→ 実行設定の実行状況が「✅完了」になるまで待つ → 出力シートをチェック → Q-mate に入稿
"""
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta

# 実行設定シートの列。通勤用と入寮用で GAS が違い、列の並びも違う（GAS の CONFIG_COLUMNS と同じ並び）。
# 予約行はこの並びで A 列から書き、その右の「実行状況」列を読んで生成の完了を待つ。
CONFIG_FIELDS = {
    "通勤": ["グループ番号", "作成日", "通勤か入寮か", "雇用形態", "職種番号", "会社名", "原稿数", "更新種別",
             "ステータス", "画像カテゴリー", "給与パターン", "夜勤の有無", "スタンバイキーワード", "タイトル(施策)",
             "求人ボックスワード", "職種名選択"],
    "入寮": ["グループ番号", "作成日", "通勤か入寮か", "雇用形態", "職種番号", "会社名", "原稿数", "更新種別",
             "ステータス", "画像カテゴリー", "給与パターン", "夜勤の有無", "スタンバイキーワード",
             "求人ボックスワード", "職種名選択"],
}
COMMUTE_TYPES = tuple(CONFIG_FIELDS)
# 夜勤有無の選び方（元の実行設定の「夜勤の有無」と同じ3つ）。
# 「夜勤あり(2時3時)」は、土台の「勤務時間 夜勤あり 2時3時」の列から勤務時間を選ぶ。給与は夜勤ありと同じ扱い
NIGHT_CHOICES = ("夜勤あり", "夜勤あり(2時3時)", "夜勤なし")


def night_shift_of(v) -> str:
    """入稿予定表の夜勤有無を、3つのどれかにそろえる。前のチェックボックス（TRUE/FALSE）も読む。
    空欄は ""、読めない値はそのまま返す（実行のときに止める）。"""
    raw = str(v).strip()
    s = re.sub(r"\s", "", unicodedata.normalize("NFKC", raw))
    if s.upper() == "TRUE":
        return "夜勤あり"
    if s.upper() == "FALSE":
        return "夜勤なし"
    if not s:
        return ""
    if "なし" in s or "無" in s:
        return "夜勤なし"
    if "2時" in s:
        return "夜勤あり(2時3時)"
    if "あり" in s or "有" in s or s == "夜勤":
        return "夜勤あり"
    return raw
CONFIG_DATA_START_ROW = 4


def status_column(commute: str) -> int:
    """実行状況の列番号（通勤用は Q 列、入寮用は P 列）。"""
    return len(CONFIG_FIELDS[commute]) + 1


@dataclass
class PlanRow:
    row: int          # 入稿予定表の行番号
    run_date: date | None
    company: str
    category: str     # 「1クルマ」など、実行設定の職種番号と同じ表記
    night_shift: str  # 夜勤あり / 夜勤あり(2時3時) / 夜勤なし（空欄なら ""）
    count: int
    commute: str = ""     # 通勤 / 入寮（空欄なら settings.json の schedule_default_commute）
    employment: str = ""  # 正社員 / 契約社員 など
    status: str = ""      # 公開 / 下書き
    title_choice: str = ""  # 6重め・7軽めの職種名選択（「7軽め｜防犯カメラの検査」または職種名だけ）
    standby_keyword: str = ""  # スタンバイキーワード（空欄なら GAS が自動で選ぶ）
    box_word: str = ""         # 求人ボックスワード（空欄なら settings.json の defaults）
    title_pattern: str = ""    # タイトルパターン（Q-mate_タイトル編集のパターン名。空欄なら今までの作り方）

    @property
    def night(self) -> bool:
        """夜勤ありか（2時3時も夜勤あり）。給与の決め方に使う。"""
        return self.night_shift.startswith("夜勤あり")

    @property
    def night_label(self) -> str:
        return self.night_shift or "（夜勤有無が空欄）"

    @property
    def key(self) -> str:
        d = self.run_date.isoformat() if self.run_date else "日付なし"
        return "|".join([str(self.row), d, self.company, self.category, self.night_shift,
                         str(self.count), self.commute, self.employment, self.status, self.title_choice,
                         self.standby_keyword, self.box_word] + ([self.title_pattern] if self.title_pattern else []))


def parse_date(s, today: date) -> date | None:
    if isinstance(s, (int, float)) and not isinstance(s, bool):
        # スプレッドシートの日付のシリアル値（表示形式に関係なく、セルに入っている日付そのもの）
        return date(1899, 12, 30) + timedelta(days=int(s))
    s = str(s).strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})[/月](\d{1,2})日?", s)
    return date(today.year, int(m[1]), int(m[2])) if m else None


def read_plan(table: list[list[str]], today: date) -> list[PlanRow]:
    """入稿予定表（1行目が見出し）から、会社・職種・原稿数がそろった行を読む。

    実行日は表示形式で「11/2」のように見えていても正しく読めるよう、
    シートからは書式を当てない値（日付はシリアル値）で受け取る。
    """
    if not table:
        return []
    head = [header_name(h) for h in table[0]]
    col = {n: head.index(n) for n in ("実行日", "会社", "職種", "夜勤有無", "原稿数")}
    # あとから足した列。無ければ空欄として扱う
    for n in ("通勤/入寮", "雇用形態", "入稿ステータス", "職種名選択", "スタンバイキーワード", "求人ボックスワード",
              "タイトルパターン"):
        if n in head:
            col[n] = head.index(n)
    rows = []
    for i, r in enumerate(table[1:], start=2):
        get = lambda n: str(r[col[n]]).strip() if n in col and col[n] < len(r) else ""
        if not (get("会社") and get("職種") and get("原稿数")):
            continue
        count = int(re.sub(r"[^\d]", "", get("原稿数")) or 0)
        raw_date = r[col["実行日"]] if col["実行日"] < len(r) else ""
        rows.append(PlanRow(i, parse_date(raw_date, today), get("会社"), get("職種"),
                            night_shift_of(get("夜勤有無")), count,
                            get("通勤/入寮"), employment_type(get("雇用形態")), get("入稿ステータス"),
                            get("職種名選択"), get("スタンバイキーワード"), get("求人ボックスワード"),
                            get("タイトルパターン")))
    return rows


def header_name(h) -> str:
    """見出し「職種名選択\n(6重め/7軽めのみ・必須)」→「職種名選択」。改行やかっこの補足を除く。"""
    s = str(h).strip().split("\n")[0]
    return re.split(r"[（(]", s)[0].strip()


@dataclass
class TakedownRow:
    """ステータス変更シート（前の取り下げ予定表）の1行。入稿はせず、前に入れた原稿を削除（取り下げ）するか、
    ステータスを変える（変更後ステータス。「変更後ステータス」列が無い古いシートは削除）。"""
    row: int
    run_date: date | None
    company: str
    date_from: date | None  # 求人メモの作成日がこの日から
    date_to: date | None    # この日まで（どちらも空欄なら全期間）
    memo: str = ""          # メモにこの文字を含む原稿だけ
    status: str = ""        # 取り出すステータス（空欄なら settings.json の takedown.export_status）
    keep_memo: str = ""     # メモにこの文字（改行・「、」区切りで複数）を含む原稿は取り下げずに残す
    to_status: str = "削除"  # 削除（取り下げ）／公開／下書き／終了。空欄は problem() で止める

    @property
    def key(self) -> str:
        f = lambda d: d.isoformat() if d else ""
        parts = ["取り下げ", str(self.row), f(self.run_date), self.company, f(self.date_from), f(self.date_to),
                 self.memo, self.status]
        return "|".join(parts + ([self.keep_memo] if self.keep_memo else [])
                        + ([self.to_status] if not self.is_delete else []))

    @property
    def is_delete(self) -> bool:
        return self.to_status in ("削除", "取り下げ")

    def problem(self) -> str:
        if not self.to_status:
            return "「変更後ステータス」を選んでください（削除／公開／下書き／終了）"
        if not self.is_delete and self.to_status not in ("公開", "下書き", "終了"):
            return f"「変更後ステータス」の「{self.to_status}」が読めません（削除／公開／下書き／終了）"
        return ""


def read_takedown_plan(table: list[list], today: date) -> list[TakedownRow]:
    """ステータス変更シート（前の取り下げ予定表。1行目が見出し）から、会社が入っている行を読む。"""
    if not table:
        return []
    head = [header_name(h) for h in table[0]]
    col = {n: head.index(n) for n in ("実行日", "会社") if n in head}
    if len(col) < 2:
        return []
    for n in ("作成日から", "作成日まで", "メモに含む文字", "対象ステータス", "残すメモ", "変更後ステータス"):
        if n in head:
            col[n] = head.index(n)
    raw = lambda r, n: r[col[n]] if n in col and col[n] < len(r) else ""
    rows = []
    for i, r in enumerate(table[1:], start=2):
        company = str(raw(r, "会社")).strip()
        if not company:
            continue
        d = lambda n: parse_date(raw(r, n), today) if str(raw(r, n)).strip() else None
        rows.append(TakedownRow(i, d("実行日"), company, d("作成日から"), d("作成日まで"),
                                str(raw(r, "メモに含む文字")).strip(), str(raw(r, "対象ステータス")).strip(),
                                str(raw(r, "残すメモ")).strip(),
                                str(raw(r, "変更後ステータス")).strip() if "変更後ステータス" in col else "削除"))
    return rows


@dataclass
class StatusRow:
    """ステータス変更シートの1行（求人メモで指定した原稿のステータスを変える）。"""
    row: int
    run_date: date | None
    company: str
    memos: str              # 求人メモ（改行・「、」区切りで複数）
    status: str = ""        # 取り出すステータス（空欄なら settings.json の status_change.export_status）
    to_status: str = ""     # 変更後ステータス

    @property
    def key(self) -> str:
        f = lambda d: d.isoformat() if d else ""
        return "|".join(["掲載状況変更", str(self.row), f(self.run_date), self.company, self.memos, self.status,
                         self.to_status])


def read_status_plan(table: list[list], today: date) -> list[StatusRow]:
    """ステータス変更シート（1行目が見出し）から、会社が入っている行を読む。"""
    if not table:
        return []
    head = [header_name(h) for h in table[0]]
    col = {n: head.index(n) for n in ("実行日", "会社", "求人メモ", "対象ステータス", "変更後ステータス") if n in head}
    if not {"実行日", "会社", "求人メモ", "変更後ステータス"} <= set(col):
        return []
    raw = lambda r, n: r[col[n]] if n in col and col[n] < len(r) else ""
    rows = []
    for i, r in enumerate(table[1:], start=2):
        company = str(raw(r, "会社")).strip()
        if not company:
            continue
        run = parse_date(raw(r, "実行日"), today) if str(raw(r, "実行日")).strip() else None
        rows.append(StatusRow(i, run, company, str(raw(r, "求人メモ")).strip(), str(raw(r, "対象ステータス")).strip(),
                              str(raw(r, "変更後ステータス")).strip()))
    return rows


def employment_type(s: str) -> str:
    """「正社員」→「正社員（人材紹介）」のように、実行設定（Q-mate）の表記にそろえる。"""
    s = s.strip()
    if not s or "（" in s or s == "その他":
        return s
    return f"{s}（人材紹介）"


def salary_pattern(category: str, night: bool, rules: dict, default: str) -> str:
    """給与下限の決まり（rules.json の salary_floor）から、GAS の給与パターン「35万」などを決める。"""
    job = re.sub(r"^\d+", "", category)
    floor = rules.get("salary_floor", {}).get(job, {}).get("夜勤あり" if night else "夜勤なし")
    return f"{floor // 10000}万" if floor else default


def commute_of(plan: PlanRow, default: str) -> str:
    """その行を通勤用・入寮用のどちらの GAS で作るか。"""
    c = plan.commute or default
    if c not in COMMUTE_TYPES:
        raise ValueError(f"通勤/入寮の値「{c}」が読めません（通勤 か 入寮 を入れてください）")
    return c


def config_row(plan: PlanRow, commute: str, target: dict, rules: dict, today: date, run_id: str,
               status: str | None = None, count: int | None = None) -> list:
    """実行設定に書く予約行。target は settings.json の schedule_targets の通勤・入寮のどちらか。"""
    defaults = target.get("defaults", {})
    if re.sub(r"^\d+", "", plan.category) in ("重め", "軽め") and not plan.title_choice:
        raise ValueError(f"{plan.category} は入稿予定表の「職種名選択」列に職種名を入れてください")
    if plan.night_shift not in NIGHT_CHOICES:
        raise ValueError(f"入稿予定表 {plan.row}行目の夜勤有無「{plan.night_shift or '空欄'}」が読めません"
                         f"（{' / '.join(NIGHT_CHOICES)} のどれかを選んでください）")
    pattern = defaults.get("給与パターン", "")
    if target.get("salary_from_floor"):
        pattern = salary_pattern(plan.category, plan.night, rules, pattern or "基本")
    v = {
        "グループ番号": f"予定{plan.row}_{run_id}-1",
        "作成日": today.strftime("%Y/%m/%d"),
        "通勤か入寮か": commute,
        "職種番号": plan.category,
        "会社名": plan.company,
        "原稿数": count or plan.count,
        "給与パターン": pattern,
        "夜勤の有無": plan.night_shift,
        "職種名選択": title_choice(plan),
    }
    for k, val in (("雇用形態", plan.employment), ("ステータス", status or plan.status),
                   ("スタンバイキーワード", plan.standby_keyword), ("求人ボックスワード", plan.box_word)):
        if val:
            v[k] = val
    for k in ("雇用形態", "更新種別", "ステータス", "画像カテゴリー", "スタンバイキーワード",
              "タイトル(施策)", "求人ボックスワード"):
        v.setdefault(k, defaults.get(k, ""))
    return [v[f] for f in CONFIG_FIELDS[commute]]


def title_choice(plan: PlanRow) -> str:
    """職種名選択を GAS のプルダウンと同じ「7軽め｜職種名」の形にそろえる。"""
    t = plan.title_choice.strip()
    if not t or "｜" in t:
        return t
    return f"{plan.category}｜{t}"


def row_ranges(rows: list[int]) -> str:
    """[4, 5, 6, 9] → 「4〜6、9」"""
    parts, start = [], None
    for i, r in enumerate(rows):
        if start is None:
            start = r
        if i + 1 == len(rows) or rows[i + 1] != r + 1:
            parts.append(str(start) if start == r else f"{start}〜{r}")
            start = None
    return "、".join(parts)


def output_sheets(status_text: str) -> list[str]:
    """実行状況「✅完了(…) 500件 → 出力_A, 出力_B」から出力シート名を取り出す。"""
    if "→" not in status_text:
        return []
    return [s.strip() for s in status_text.split("→", 1)[1].split(",") if s.strip()]


class GasRunner:
    """GAS のウェブアプリ（gas/qmate_agent_api.gs）に生成を頼む。"""

    def __init__(self, url: str, token: str):
        self.url, self.token = url, token

    def run(self) -> None:
        import requests

        try:
            r = requests.post(self.url, json={"token": self.token, "action": "run"}, timeout=400)
        except requests.Timeout:
            return  # GAS 側は動き続けているので、実行設定の実行状況を見て待つ
        try:
            body = r.json()
        except ValueError:
            raise RuntimeError(f"GAS の応答が読めません（HTTP {r.status_code}）。ウェブアプリの URL とアクセス設定を確認してください")
        if not body.get("ok"):
            raise RuntimeError(f"GAS がエラーを返しました: {body.get('error')}")


def wait_generated(book, row: int, col: int, timeout_s: int, interval_s: int, log) -> str:
    """実行設定の実行状況が完了かエラーになるまで待ち、その文言を返す。"""
    deadline = time.monotonic() + timeout_s
    while True:
        text = book.config_status(row, col)
        if text.startswith("✅") or text.startswith("❌"):
            return text
        # GAS は全体の進み具合を、実行状況の列の1行目（通勤用は Q1、入寮用は P1）に書く。
        # 予約行に届く前にエラーで止まると、予約行の実行状況は空欄のままなので、ここで気づく
        overall = book.config_status(1, col)
        if overall.startswith("⏹") or overall.startswith("❌"):
            raise RuntimeError(f"GAS がエラーで止まりました（実行設定の1行目: {overall}）。"
                               "そのスプレッドシートでメニューの③を押すと、エラーの内容が表示されます")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{timeout_s // 60}分待っても生成が終わりませんでした（実行設定 {row}行目: {text or '空欄'}）")
        log(f"  生成を待っています（実行設定 {row}行目: {text or '待機中'}）")
        time.sleep(interval_s)
