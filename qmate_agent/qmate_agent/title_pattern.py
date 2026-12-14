"""タイトルパターン（求人ボックス用職種名＝T列の作り方のプリセット）。

本体の「Q-mate_タイトル編集」シートに1行1パターンで登録し、入稿予定表の「タイトルパターン」列で選ぶ
（空欄なら今までどおりの作り方。設定の タイトル(施策) ＝ タイトル2(施策)）。

  パターン名        型                                                       部品のシート      部品の列                       くり返す部品
  パターン1(今の形)  「{職種名}」{夜勤}／{固定}／{待遇}／{ターゲット層}／{求人ボックスワード}  タイトル          固定=G、待遇=I、ターゲット層=K   待遇×3
  パターン2(施策案)  「{ターゲット層}」{職種名}／{夜勤}／{待遇}／{求人ボックスワード}        タイトル(施策案)  ターゲット層=F、待遇=L、求人ボックスワード=N

- 型の {名前} が部品。{職種名}（ツールが選んだ職種名）・{夜勤}（二交代・夜勤あり／なし）・
  {求人ボックスワード}（入稿予定表の値）は決まった部品。それ以外は「部品の列」で土台のシートの列を指定し、
  その列（A列が番号の行）の言葉から選ぶ。3行目の見出しは見ない。
- {求人ボックスワード} に列を書くと、入稿予定表と設定の初期値がどちらも空欄のときにその列から選ぶ。
- くり返す部品（例 待遇×3）は、50文字に入るだけ最大の数まで「／」でつないで入れる。
- 50文字の合わせ方は今までと同じ考え方：部品を選び直す → 短い言葉にする → 求人ボックスワードを外す →
  くり返す部品を減らす。職種名と夜勤は必ず残す。
- 型は「／」で区切った区間ごとに組み立て、部品が空になった区間は「／」ごと消す。空になった「」も消す。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

SHEET = "Q-mate_タイトル編集"
HEADERS = ["パターン名", "型", "部品のシート", "部品の列", "くり返す部品", "説明"]
FIXED = ("職種名", "夜勤", "求人ボックスワード")
SEP = "／"

EXAMPLES = [
    ["パターン1(今の形)", "「{職種名}」{夜勤}／{固定}／{待遇}／{ターゲット層}／{求人ボックスワード}", "タイトル",
     "固定=G、待遇=I、ターゲット層=K", "待遇×3",
     "12/04 まで使っていた形（予定表のタイトルパターンが空欄のときと同じ）。待遇は50文字に入るだけ最大3つ"],
    ["パターン2(施策案)", "「{ターゲット層}」{職種名}／{夜勤}／{待遇}／{求人ボックスワード}", "タイトル(施策案)",
     "ターゲット層=F、待遇=L、求人ボックスワード=N", "",
     "ターゲット層を先頭に。最後は予定表の求人ボックスワード（予定表も設定の初期値も空欄なら N列の言葉）"],
]


def _norm(s) -> str:
    return re.sub(r"[\s　]", "", unicodedata.normalize("NFKC", str(s or "")))


def col_index(letter: str) -> int:
    """'G' → 6、'AA' → 26。読めなければ -1。"""
    s = _norm(letter).upper()
    if not re.fullmatch(r"[A-Z]{1,2}", s):
        return -1
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def col_letter(i: int) -> str:
    """6 → 'G'。"""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_columns(text: str) -> tuple[dict, list]:
    """「固定=G、待遇=I」→ ({'固定': 6, '待遇': 8}, 読めなかった書き方の一覧)。"""
    cols, bad = {}, []
    for item in re.split(r"[、,，\n]+", str(text or "")):
        item = item.strip()
        if not item:
            continue
        m = re.fullmatch(r"(.+?)\s*[=＝:：]\s*([A-Za-zＡ-Ｚａ-ｚ]{1,2})\s*列?", item)
        if not m or col_index(m.group(2)) < 0:
            bad.append(item)
            continue
        cols[m.group(1).strip()] = col_index(m.group(2))
    return cols, bad


def parse_repeat(text: str) -> tuple[str, int]:
    """「待遇×3」「待遇=3」「待遇 3」→ ('待遇', 3)。空欄なら ('', 1)。"""
    s = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not s:
        return "", 1
    m = re.fullmatch(r"(.+?)\s*[×xX*=:\s]\s*(\d+)\s*(個|つ)?", s)
    if m:
        return m.group(1).strip(), max(1, int(m.group(2)))
    return s, 1


def placeholders(template: str) -> list[str]:
    out = []
    for n in re.findall(r"[{｛]([^{}｛｝]+)[}｝]", template or ""):
        n = n.strip()
        if n not in out:
            out.append(n)
    return out


@dataclass
class TitlePattern:
    name: str
    template: str
    sheet: str
    columns: dict
    repeat: str = ""
    repeat_max: int = 1
    bad_columns: list = field(default_factory=list)
    pools: dict = field(default_factory=dict)

    @property
    def parts(self) -> list[str]:
        return placeholders(self.template)

    def problems(self) -> list[str]:
        """登録内容の誤り（空なら使える）。"""
        out = []
        if not self.template.strip():
            out.append("「型」が空欄です")
        if not any(p in ("職種名",) for p in self.parts):
            out.append("型に {職種名} がありません")
        if not self.sheet.strip() and any(p not in FIXED for p in self.parts):
            out.append("「部品のシート」が空欄です")
        for b in self.bad_columns:
            out.append(f"部品の列「{b}」が読めません（「待遇=I」のように 名前=列 で書いてください）")
        for p in self.parts:
            if p not in FIXED and p not in self.columns:
                out.append(f"型の {{{p}}} の列が「部品の列」にありません")
        if self.repeat and self.repeat not in self.parts:
            out.append(f"くり返す部品「{self.repeat}」が型にありません")
        if self.repeat in FIXED:
            out.append(f"{{{self.repeat}}} はくり返せません")
        return out


def read_patterns(table: list[list]) -> dict[str, TitlePattern]:
    """「Q-mate_タイトル編集」シート（1行目が見出し）→ {パターン名: TitlePattern}。"""
    if not table:
        return {}
    head = [re.split(r"[（(\n]", str(h).strip())[0].strip() for h in table[0]]
    idx = {h: head.index(h) for h in HEADERS if h in head}
    get = lambda r, h: str(r[idx[h]]).strip() if h in idx and idx[h] < len(r) else ""
    out = {}
    for r in table[1:]:
        name = get(r, "パターン名")
        if not name or name in out:
            continue
        cols, bad = parse_columns(get(r, "部品の列"))
        rep, n = parse_repeat(get(r, "くり返す部品"))
        out[name] = TitlePattern(name, get(r, "型"), get(r, "部品のシート"), cols, rep, n, bad)
    return out


def load_pools(p: TitlePattern, values: list[list]) -> None:
    """部品のシートの値から、部品ごとの言葉の一覧を作る（A列が番号の行。無ければ4行目から）。"""
    numbered = [r for r in values if r and re.fullmatch(r"\d+", str(r[0]).strip())]
    rows = numbered or values[3:]
    p.pools = {}
    for name, c in p.columns.items():
        pool = []
        for r in rows:
            v = str(r[c]).strip() if c < len(r) else ""
            if v and v not in pool:
                pool.append(v)
        p.pools[name] = pool


def render(template: str, values: dict) -> str:
    """型に値を入れる。値が一覧なら「／」でつなぐ。部品が全部空になった区間は「／」ごと消す。"""
    pieces = []
    for seg in re.split(r"[／/]", template):
        names = placeholders(seg)
        empty = True

        def sub(m):
            nonlocal empty
            v = values.get(m.group(1).strip(), "")
            v = SEP.join(x for x in v if x) if isinstance(v, (list, tuple)) else str(v or "")
            if v:
                empty = False
            return v
        s = re.sub(r"[{｛]([^{}｛｝]+)[}｝]", sub, seg)
        if names and empty:
            continue
        s = re.sub(r"「」|【】|＜＞|『』|\(\)|（）", "", s)
        if s:
            pieces.append(s)
    return SEP.join(pieces)
