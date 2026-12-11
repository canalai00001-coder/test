"""入稿予定表（Q-mate 版の入稿予定表のヒトマネ版）。

担当者は【AI用】ヒトマネ 求人原稿自動生成 の「入稿予定表」シートに予定を入れるだけ。ツールが実行日の行を拾い、
原稿を作る（generator。GAS の③と同じ作り方）→ チェック → 選んだ会社のヒトマネに入稿 → 実行結果を書き戻す、までを行う。

- 1行＝1回の生成予約（GAS の「ヒトマネ実行設定」の1行と同じ中身）。グループは行ごとに分ける（グループ番号「予定<行>」）。
- 作り方は2つ。「通常」（空欄も）は【AI用】ヒトマネの GAS と同じ作り方（generator.py。新FMT だけ）。
  「施策」は ＜ヒトマネ/施策用＞ の GAS と同じ作り方（shisaku.py）で、フォーマット（旧FMT/新FMT）・職種名指定・分類・
  勤務地_都道府県・勤務地_市区町村 が使える。画像は3枚（画像カテゴリー・転職サポート・社名入り）になる。
  旧FMT は管理画面の「旧原稿形式CSV取込」から入稿する。
- 募集番号の先頭が空欄なら、その会社にツールで前回入稿した続きの番号を使う（state/entry_numbers.json）。
  初めての会社は入れてもらう。
- 入稿した原稿の職種名・仕事内容は、共有の「ツール使用履歴」シート（shared_usage。ほかのPCの分も入る）と
  このパソコンの記録（state/usage_local.json）に残し、次に作るときに使用履歴と合わせて
  避ける。土台の使用履歴シートには書かない（GAS から切り替えるときに書く）。
- 取り下げは予定表では行わない（取り下げは担当者が条件と件数を確かめてから行う決まりのため）。
"""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import config, generator, shisaku

SHEET = "入稿予定表"
LIST_SHEET = "_入稿予定表_プルダウン（自動生成・編集不要）"


def configure(settings: dict) -> None:
    """入稿予定表とプルダウン候補のシート名を settings.json の plan_sheet / plan_list_sheet にする
    （Q-mate と同じブックに置くとき、Q-mate の「入稿予定表」と名前が重ならないように「ヒトマネ_入稿予定表」などにする）。"""
    global SHEET, LIST_SHEET
    SHEET = str(settings.get("plan_sheet") or "入稿予定表")
    LIST_SHEET = str(settings.get("plan_list_sheet") or "_入稿予定表_プルダウン（自動生成・編集不要）")
# 見出し（改行やかっこのあとは担当者向けの補足。読むときは名前だけを見る）
HEADERS = ["実行日", "会社", "職種", "夜勤有無", "通勤/入寮", "雇用形態", "入稿ステータス",
           "作り方\n(空欄=通常)", "フォーマット\n(空欄=新FMT)",
           "原稿数\n(空欄=勤務地の数)", "画像カテゴリー", "給与パターン\n(空欄=基本)",
           "職種名選択\n(通常のみ・6重め/7軽めは必須・ほかは空欄=自動)",
           "職種名指定\n(施策のみ・空欄=ランダム)", "分類\n(施策の6重め/7軽めは必須)",
           "勤務地_都道府県\n(施策のみ・空欄=全勤務地)", "勤務地_市区町村\n(施策のみ・空欄=県内すべて)",
           "タイトル末尾ワード\n(空欄=タイトルシートの値)",
           "募集番号の先頭\n(空欄=前回の続き)", "実行結果", "メモ"]
REQUIRED = ("実行日", "会社", "職種")
DEFAULTS = {"通勤/入寮": "通勤", "雇用形態": "正社員", "入稿ステータス": "掲載", "給与パターン": "基本", "作り方": "通常",
            "フォーマット": "新FMT"}
METHODS = ("通常", "施策")
SHISAKU_ONLY = ("職種名指定", "分類", "勤務地_都道府県", "勤務地_市区町村")


def header_name(h) -> str:
    """見出しの名前（改行やかっこのあとの補足は見ない。「職種名指定(空欄=ランダム)」→「職種名指定」）。"""
    return re.split(r"[\n(（]", str(h).strip())[0].strip()


@dataclass
class PlanRow:
    row: int
    run_date: date | None
    company: str
    category: str
    night: bool
    commute: str
    employment: str
    status: str
    count: str
    image: str
    salary: str
    title_choice: str
    dedup_word: str
    prefix: str
    result: str
    method: str = "通常"
    fmt: str = "新FMT"
    title_spec: str = ""
    bunrui: str = ""
    pref: str = ""
    city: str = ""

    @property
    def key(self) -> str:
        """実行済みかどうかを覚えるための印（中身が変われば別の予定とみなす）。"""
        d = self.run_date.isoformat() if self.run_date else "日付なし"
        parts = [str(self.row), d, self.company, self.category, "夜勤あり" if self.night else "夜勤なし",
                 self.commute, self.employment, self.status, self.count, self.image, self.salary,
                 self.title_choice, self.dedup_word, self.prefix]
        if self.method != "通常" or self.fmt != "新FMT" or self.title_spec or self.bunrui or self.pref or self.city:
            parts += [self.method, self.fmt, self.title_spec, self.bunrui, self.pref, self.city]  # 前からの行は印を変えない
        return "|".join(parts)

    @property
    def shisaku(self) -> bool:
        return self.method == "施策"

    def problem(self) -> str | None:
        """この行をそのまま作れない理由（作り方と、施策だけの列の組み合わせ）。"""
        if self.method not in METHODS:
            return f"作り方「{self.method}」は「通常」か「施策」にしてください"
        if self.fmt not in ("新FMT", "旧FMT"):
            return f"フォーマット「{self.fmt}」は「新FMT」か「旧FMT」にしてください"
        if not self.shisaku:
            used = [n for n, v in zip(SHISAKU_ONLY, (self.title_spec, self.bunrui, self.pref, self.city)) if v]
            if used:
                return f"「{'」「'.join(used)}」は作り方が「施策」のときだけ使います（作り方を「施策」にするか、空欄にしてください）"
            if self.fmt == "旧FMT":
                return "通常の作り方で作れるのは新FMT だけです（旧FMT は作り方を「施策」にしてください）"
        elif self.title_choice:
            return "施策の作り方では「職種名選択」は使いません。職種名を決めるときは「職種名指定」に入れてください"
        return None


def parse_date(s, today: date) -> date | None:
    if isinstance(s, (int, float)) and not isinstance(s, bool):
        return date(1899, 12, 30) + timedelta(days=int(s))  # 日付のシリアル値
    s = str(s or "").strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})[/月](\d{1,2})日?", s)
    return date(today.year, int(m[1]), int(m[2])) if m else None


def read_plan(table: list[list], today: date) -> list[PlanRow]:
    """入稿予定表（1行目が見出し）から、実行日・会社・職種の入った行を読む。"""
    if not table:
        return []
    head = [header_name(h) for h in table[0]]
    missing = [n for n in REQUIRED if n not in head]
    if missing:
        raise RuntimeError(f"入稿予定表の見出しに「{'」「'.join(missing)}」がありません（操作画面の「入稿予定表を作る・整える」で直せます）")
    col = {header_name(h): i for i, h in enumerate(HEADERS) if header_name(h) in head}
    col = {n: head.index(n) for n in col}
    rows = []
    for i, r in enumerate(table[1:], start=2):
        raw = lambda n: r[col[n]] if n in col and col[n] < len(r) else ""
        get = lambda n: str(raw(n)).strip()
        if not (get("会社") and get("職種")):
            continue
        night = get("夜勤有無")
        rows.append(PlanRow(i, parse_date(raw("実行日"), today), get("会社"), get("職種"),
                            night.upper() in ("TRUE", "あり", "夜勤あり", "1", "○"),
                            get("通勤/入寮") or DEFAULTS["通勤/入寮"], get("雇用形態") or DEFAULTS["雇用形態"],
                            get("入稿ステータス") or DEFAULTS["入稿ステータス"], get("原稿数"), get("画像カテゴリー"),
                            get("給与パターン") or DEFAULTS["給与パターン"], get("職種名選択"), get("タイトル末尾ワード"),
                            get("募集番号の先頭"), get("実行結果"), get("作り方") or DEFAULTS["作り方"],
                            (get("フォーマット") or DEFAULTS["フォーマット"]).upper().replace("ＦＭＴ", "FMT"),
                            get("職種名指定"), get("分類"), get("勤務地_都道府県"), get("勤務地_市区町村")))
    return rows


def title_choice(p: PlanRow) -> str:
    """職種名選択を GAS のプルダウンと同じ「7軽め｜職種名」の形にそろえる。"""
    t = p.title_choice.strip()
    return t if not t or "｜" in t else f"{p.category}｜{t}"


def to_targets(plans: list[PlanRow], today: date, numbers: dict) -> list[generator.Target]:
    """予定の行 → 生成の予約（1行＝1グループ「予定<行>」）。募集番号の先頭が空なら、会社ごとの前回の続きを最初の行に使う。"""
    out, first = [], set()
    for p in plans:
        prefix = p.prefix
        if not prefix and p.company not in first:
            prefix = numbers.get(p.company, "")
            if not prefix:
                raise RuntimeError(f"{p.row}行目：{p.company} をツールで入稿するのは初めてのため、「募集番号の先頭」を入れてください"
                                   "（例：canalbenefits200001）")
        first.add(p.company)
        count = p.count.replace(",", "")
        out.append(generator.Target(
            sheet_row=p.row, group_id=f"予定{p.row}", seq=1, creation_date=f"{today:%Y/%m/%d}", commute=p.commute,
            employment=p.employment, category=p.category, company=p.company, format=p.fmt,
            count=None if count == "" else (int(count) if count.isdigit() else float("nan")), count_raw=p.count,
            entry_prefix=prefix, status=p.status, image_category=p.image, salary_pattern=p.salary,
            night_shift="夜勤あり" if p.night else "夜勤なし", paired_title="" if p.shisaku else title_choice(p),
            title_dedup_word=p.dedup_word, exec_status="", title_spec=p.title_spec, bunrui=p.bunrui, pref=p.pref,
            city=p.city))
    return out


# ---------------------------------------------------------------- このパソコンの記録

def _load(name: str):
    path = config.STATE_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _save(name: str, data) -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (config.STATE_DIR / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def entry_numbers() -> dict:
    """会社ごとの、次に使う募集番号（ツールで入稿したときに進める）。"""
    return _load("entry_numbers.json") or {}


def next_number(last: str) -> str:
    return generator._entry_numbers(last)(1)


def remember_number(company: str, last_entry: str) -> None:
    nums = entry_numbers()
    nums[company] = next_number(last_entry)
    _save("entry_numbers.json", nums)


def record_usage(meta: dict) -> None:
    """入稿した原稿の職種名・仕事内容を、このパソコンの使用履歴に足す（土台のシートには書かない）。"""
    data = _load("usage_local.json") or {"titles": [], "contents": []}
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    company, category = meta["company"], meta["category"]
    for tc in meta.get("title_counts", []):
        for title, n in tc.items():
            data["titles"].append([company, category, title, "1", str(n), stamp])
    for cc in meta.get("content_counts", []):
        data["contents"].extend([company, category, c] for c in cc)
    if meta.get("loc_records"):  # 施策：会社×勤務地×職種名
        data.setdefault("locations", []).extend(meta["loc_records"])
    _save("usage_local.json", data)
    # ほかのPCも避けられるよう、共有の「ツール使用履歴」シートにも足す（書けなければ次に送る）
    from . import shared_usage
    added = {"titles": [], "contents": [], "locations": list(meta.get("loc_records") or [])}
    for tc in meta.get("title_counts", []):
        for title, n in tc.items():
            added["titles"].append([company, category, title, "1", str(n), stamp])
    for cc in meta.get("content_counts", []):
        added["contents"].extend([company, category, c] for c in cc)
    shared_usage.record(added, config.load("settings.json"))


def merge_usage(usage: generator.Usage) -> generator.Usage:
    """土台の使用履歴に、ツールが入稿した分（ほかのPCの分も。shared_usage）を足す（同じ実行の後ろの予約が避けるのと同じ考え方）。"""
    from . import shared_usage, usage_log
    data = shared_usage.load(areas=usage_log.H_NORMAL)
    usage.title_rows.extend([list(r) for r in data.get("titles", [])])
    for comp, cat, content in data.get("contents", []):
        usage.content_used.setdefault(f"{comp}||{cat}", set()).add(content)
    return usage


def merge_shisaku_usage(base):
    """施策用の土台の使用履歴に、ツールが入稿した分（ほかのPCの分も。shared_usage）を足す。"""
    from . import shared_usage, usage_log
    return shisaku.remember_local(base, shared_usage.load(areas=usage_log.H_SHISAKU))


def done() -> dict:
    return _load("schedule.json") or {}


def mark_done(p: PlanRow, text: str) -> None:
    d = done()
    d[p.key] = {"row": p.row, "result": text, "finished_at": datetime.now().isoformat(timespec="seconds")}
    _save("schedule.json", d)


# ---------------------------------------------------------------- シートを作る・整える（書き込み）

def _q(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


# 選んだ値で中身が変わるプルダウン（元の施策の土台の onEdit と同じ動き）。シートで選び直したときは、【AI用】の GAS
# （hitomane_agent/gas/入稿予定表.js）が付け直す。候補は隠しシートの「<列名>｜<キー>」の列に置く。
DEPENDENT = ("職種名指定", "職種名選択", "勤務地_市区町村")
HEAVY_LIGHT = tuple(generator.CATEGORY_NUMBER_LABEL[c] for c in ("重め", "軽め"))


def list_key(kind: str, values: dict) -> str:
    """その行の「職種名指定」などの候補を置いた列の名前（候補が無いときは ""）。GAS の hmPlanListKey_ と同じ。"""
    cat, bunrui, pref = values.get("職種", ""), values.get("分類", ""), values.get("勤務地_都道府県", "")
    if kind == "職種名指定" and cat:
        return f"{kind}｜{cat}｜{bunrui or '4つ全部'}" if cat in HEAVY_LIGHT else f"{kind}｜{cat}"
    if kind == "職種名選択" and cat:
        return f"{kind}｜{cat}"
    if kind == "勤務地_市区町村" and pref:
        return f"{kind}｜{pref}"
    return ""


def dependent_lists(bank: generator.Bank, sbase=None, bunrui_read=None) -> list[tuple[str, list]]:
    """選んだ値ごとの候補。職種名指定・市区町村は施策の土台（sbase）から、6重め/7軽めの職種名指定は分類ブックから。"""
    out = []
    for c in ("重め", "軽め"):
        label = generator.CATEGORY_NUMBER_LABEL[c]
        out.append((f"職種名選択｜{label}", [f"{label}｜{e['title']}" for e in bank.paired_job_data.get(c, [])]))
    for cat, titles in bank.job_titles.items():  # 通常の作り方の職種名（6重め/7軽め以外）
        if cat not in HEAVY_LIGHT:
            out.append((f"職種名選択｜{cat}", list(dict.fromkeys(str(t).strip() for t in titles if str(t).strip()))))
    if sbase is not None:
        for cat, titles in sbase.bank.job_titles.items():
            if cat not in HEAVY_LIGHT:
                out.append((f"職種名指定｜{cat}", list(dict.fromkeys(str(t).strip() for t in titles if str(t).strip()))))
    if bunrui_read is not None:
        cache = {}
        for c in ("重め", "軽め"):
            for opt in shisaku.BUNRUI_OPTIONS:
                try:
                    pool = shisaku.bunrui_pool(c, opt, bunrui_read, cache)
                except generator.GenerateError:
                    pool = []
                out.append((f"職種名指定｜{generator.CATEGORY_NUMBER_LABEL[c]}｜{opt}", [e["title"] for e in pool]))
    locs = (sbase.bank if sbase is not None else bank).locations
    for pref in dict.fromkeys(x["pref"] for x in locs):
        out.append((f"勤務地_市区町村｜{pref}", list(dict.fromkeys(x["city"] for x in locs if x["pref"] == pref and x["city"]))))
    return [(n, v) for n, v in out if v]


def setup_sheet(book, bank: generator.Bank, sbase=None, bunrui_read=None) -> list[str]:
    """入稿予定表が無ければ作り、見出し・プルダウン・1行目の固定を整える。入っている予定は消さない。

    プルダウンの候補は、土台から作った隠しシートに置いて参照する。職種名指定・職種名選択・勤務地_市区町村は、
    その行の職種・分類・都道府県に合わせた候補にする（シートで選び直したときは【AI用】の GAS が付け直す）。
    sbase は施策の土台（shisaku.Base）、bunrui_read は分類ブックの読み方。無ければその候補は付けない。
    戻り値は行ったことの説明。"""
    done_list = []
    names = [ws.title for ws in book.worksheets()]
    if SHEET not in names:
        ws = book.add_worksheet(SHEET, rows=1000, cols=len(HEADERS))
        ws.update(range_name="A1", values=[HEADERS])
        done_list.append(f"「{SHEET}」シートを作りました")
    else:
        ws = book.worksheet(SHEET)
        head = [header_name(h) for h in (ws.row_values(1) or [])]
        add = [h for h in HEADERS if header_name(h) not in head]
        if not head:
            ws.update(range_name="A1", values=[HEADERS])
            done_list.append("見出しを書きました")
        elif add:
            if ws.col_count < len(head) + len(add):
                ws.add_cols(len(head) + len(add) - ws.col_count)
            ws.update(range_name=f"{_col(len(head) + 1)}1", values=[add])
            done_list.append(f"足りない列を右に足しました：{'、'.join(header_name(h) for h in add)}")
    table = ws.get_all_values() or [[]]
    head = [header_name(h) for h in table[0]]
    rows = max(ws.row_count, 1000)

    companies = list(bank.companies)
    # 6重め/7軽めは、施策では ＜ヒトマネ＞重め軽め職種分類 から作るので、土台に無くても選べるようにする
    categories = [generator.CATEGORY_NUMBER_LABEL[c] for c in generator.CATEGORY_NAMES
                  if bank.job_titles.get(generator.CATEGORY_NUMBER_LABEL[c]) or bank.paired_job_data.get(c)
                  or c in ("重め", "軽め")]
    locs = bank.locations + (sbase.bank.locations if sbase is not None else [])
    prefs = list(dict.fromkeys(loc["pref"] for loc in locs))
    images = list(bank.images_by_category)
    lists = [("会社", companies), ("職種", categories), ("画像カテゴリー", images), ("勤務地_都道府県", prefs)]
    depend = dependent_lists(bank, sbase, bunrui_read)
    all_lists = lists + depend
    if LIST_SHEET in names:
        lst = book.worksheet(LIST_SHEET)
        lst.clear()
    else:
        lst = book.add_worksheet(LIST_SHEET, rows=10, cols=len(all_lists))
    need = max(len(x) for _, x in all_lists) + 1
    if lst.row_count < need:
        lst.add_rows(need - lst.row_count)
    if lst.col_count < len(all_lists):
        lst.add_cols(len(all_lists) - lst.col_count)
    lst.update(range_name="A1", values=[[n for n, _ in all_lists]]
               + [[(x[i] if i < len(x) else "") for _, x in all_lists] for i in range(need - 1)])
    place = {n: (i, len(v)) for i, (n, v) in enumerate(all_lists)}

    def cell_range(col_name, r0=1, r1=None):
        if col_name not in head:
            return None
        c = head.index(col_name)
        return {"sheetId": ws.id, "startRowIndex": r0, "endRowIndex": r1 or rows, "startColumnIndex": c,
                "endColumnIndex": c + 1}

    def rule(col_name, condition, strict=False, r0=1, r1=None):
        return {"setDataValidation": {"range": cell_range(col_name, r0, r1), "rule": {
            "condition": condition, "showCustomUi": True, "strict": strict}}}

    one_of = lambda vals: {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in vals]}

    def in_list(name):
        i, n = place[name]
        return {"type": "ONE_OF_RANGE",
                "values": [{"userEnteredValue": f"={_q(LIST_SHEET)}!{_col(i + 1)}2:{_col(i + 1)}{n + 1}"}]}
    reqs = [rule("実行日", {"type": "DATE_IS_VALID"}),
            rule("夜勤有無", {"type": "BOOLEAN"}),
            rule("通勤/入寮", one_of(["通勤", "入寮"])),
            rule("雇用形態", one_of(["正社員", "契約社員", "その他"])),
            rule("入稿ステータス", one_of(["掲載", "非掲載"])),
            rule("作り方", one_of(list(METHODS))),
            rule("フォーマット", one_of(["新FMT", "旧FMT"])),
            rule("分類", one_of(shisaku.BUNRUI_OPTIONS)),
            # 「25万」などは施策の作り方だけ
            rule("給与パターン", one_of([p for p in ("基本", "高額", "低額") if p in bank.salary_patterns]
                                    + shisaku.SALARY_MAN_OPTIONS))]
    for n, vals in lists:
        if vals:
            reqs.append(rule(n, in_list(n)))
    # 行ごとに変わるプルダウン：列ごと外してから、職種などが入っている行にだけ付ける
    dep_count = 0
    for kind in DEPENDENT:
        if kind not in head:
            continue
        reqs.append({"setDataValidation": {"range": cell_range(kind)}})
        for i, r in enumerate(table[1:], start=1):
            values = {n: (r[head.index(n)].strip() if n in head and head.index(n) < len(r) else "")
                      for n in ("職種", "分類", "勤務地_都道府県")}
            key = list_key(kind, values)
            if key in place:
                reqs.append(rule(kind, in_list(key), r0=i, r1=i + 1))
                dep_count += 1
    reqs = [r for r in reqs if r["setDataValidation"]["range"] is not None]  # 見出しの無い列は飛ばす
    reqs += [
        {"repeatCell": {"range": {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "wrapStrategy": "WRAP",
                                                       "backgroundColor": {"red": 0.87, "green": 0.92, "blue": 0.97}}},
                        "fields": "userEnteredFormat(textFormat,wrapStrategy,backgroundColor)"}},
        {"repeatCell": {"range": cell_range("実行日"), "cell": {"userEnteredFormat": {
            "numberFormat": {"type": "DATE", "pattern": "yyyy/mm/dd"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"updateSheetProperties": {"properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
        {"updateSheetProperties": {"properties": {"sheetId": lst.id, "hidden": True}, "fields": "hidden"}},
    ]
    book.batch_update({"requests": reqs})
    done_list.append(f"プルダウンを付けました（会社 {len(companies)}社・職種 {len(categories)}種類・画像カテゴリー {len(images)}種類・"
                     f"都道府県 {len(prefs)}。作り方・フォーマット・分類も。夜勤有無はチェックボックス）")
    note = "" if sbase is not None else "（施策の土台を読めなかったので、職種名指定の候補はありません）"
    if sbase is not None and bunrui_read is None:
        note = "（分類ブックを読めなかったので、6重め/7軽めの職種名指定の候補はありません）"
    done_list.append(f"職種・分類・都道府県で変わるプルダウン：候補 {len(depend)}通り、入っている行の {dep_count}か所に付けました{note}")
    return done_list


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _retry(fn, tries: int = 4, wait: float = 30.0):
    """Google の読み書きの回数上限（429）に当たったら、少し待ってやり直す。"""
    import time
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            if "429" not in str(e) or i == tries - 1:
                raise
            print(f"（スプレッドシートの読み書きが多すぎると言われたので、{wait:.0f}秒待ってやり直します）")
            time.sleep(wait)


def write_results(book, rows: list[int], text: str) -> None:
    """入稿予定表の rows の「実行結果」列に、同じ text をまとめて1回で書く（読み込みは見出しの1回だけ）。"""
    from gspread.utils import rowcol_to_a1

    def go():
        ws = book.worksheet(SHEET)
        head = [header_name(h) for h in ws.row_values(1)]
        if "実行結果" in head and rows:
            col = head.index("実行結果") + 1
            ws.batch_update([{"range": rowcol_to_a1(r, col), "values": [[text]]} for r in rows])
    _retry(go)


def write_result(book, row: int, text: str) -> None:
    """入稿予定表の「実行結果」列に書く。"""
    def go():
        ws = book.worksheet(SHEET)
        head = [header_name(h) for h in ws.row_values(1)]
        if "実行結果" in head:
            ws.update_cell(row, head.index("実行結果") + 1, text)
    _retry(go)
