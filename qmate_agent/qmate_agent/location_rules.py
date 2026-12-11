"""勤務地ルール（Q-mate・ヒトマネ共通。両パッケージで同じ中身）。

【AI用】Q-mate のブックの「勤務地ルール」シートに、会社ごと・期間ごとの勤務地の決まりを書いておく。
原稿を作るとき、その日に有効なルールを、土台の NG 勤務地で外したあとの勤務地に当てはめる。

  ツール      … Q-mate / ヒトマネ（空欄・両方 = 両方）
  会社        … 例「ArK」（会社名の一部でよい。ArK なら ArK株式会社 にも当たる）
  通勤/入寮   … 空欄・両方 = 両方
  種類        … 作らない（書いた勤務地を外す） / この勤務地だけ（書いた勤務地だけで作る）
  勤務地      … 「北海道、青森県、広島県廿日市市」のように並べる（県名は「県」を省いてもよい）
  開始日・終了日 … 空欄 = ずっと（その日を含む）
  メモ        … 自由に

同じ会社に「この勤務地だけ」が複数あれば、どれかに当たる勤務地を使う。「作らない」はそのあとで外す。
settings.json の location_rules.spreadsheet_id が空ならルールは使わない。
設定があるのにシートを読めないときは、ルールを守れないので例外にする（作るのを止める）。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date

from . import config

SHEET = "勤務地ルール"
HEAD = ["ツール\n(空欄=両方)", "会社", "通勤/入寮\n(空欄=両方)", "種類", "勤務地\n(「、」で区切る)",
        "開始日\n(空欄=ずっと)", "終了日\n(空欄=ずっと)", "メモ"]
EXCLUDE, ONLY = "作らない", "この勤務地だけ"
CACHE_SECONDS = 300
_cache: dict = {}


@dataclass
class Rule:
    row: int
    tool: str
    company: str
    commute: str
    kind: str
    places: list
    start: date | None
    end: date | None


def _head(h) -> str:
    return re.split(r"[\n(（]", str(h or ""))[0].strip()


def _day(v) -> date | None:
    m = re.match(r"^\s*(\d{4})[/\-.年](\d{1,2})[/\-.月](\d{1,2})", str(v or ""))
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def _norm(s: str) -> str:
    return re.sub(r"[\s　]", "", str(s or ""))


def parse(values: list[list]) -> tuple[list[Rule], list[str]]:
    """シートの値（1行目が見出し）→ (ルール, 読めなかった行の説明)。"""
    if not values:
        return [], []
    head = [_head(h) for h in values[0]]
    col = {n: head.index(n) for n in ("ツール", "会社", "通勤/入寮", "種類", "勤務地", "開始日", "終了日") if n in head}
    missing = [n for n in ("会社", "種類", "勤務地") if n not in col]
    if missing:
        raise ValueError(f"「{SHEET}」シートの1行目に {'・'.join(missing)} の見出しがありません")
    rules, bad = [], []
    for i, r in enumerate(values[1:], start=2):
        get = lambda n: str(r[col[n]]).strip() if n in col and col[n] < len(r) else ""
        company, kind, place = get("会社"), get("種類"), get("勤務地")
        if not (company or kind or place):
            continue
        if not company or kind not in (EXCLUDE, ONLY) or not place:
            bad.append(f"{i}行目（会社・種類（{EXCLUDE}/{ONLY}）・勤務地のどれかが足りない）")
            continue
        start, end = get("開始日"), get("終了日")
        if (start and not _day(start)) or (end and not _day(end)):
            bad.append(f"{i}行目（開始日・終了日が日付として読めない）")
            continue
        places = [p for p in (_norm(x) for x in re.split(r"[、,，/／・\n]+", place)) if p]
        rules.append(Rule(i, get("ツール"), company, get("通勤/入寮"), kind, places, _day(start), _day(end)))
    return rules, bad


def enabled(settings: dict) -> bool:
    return bool(str((settings.get("location_rules") or {}).get("spreadsheet_id") or "").strip())


def load(settings: dict, tool: str, log=print) -> list[Rule]:
    """そのツールに当たるルール（会社・通勤/入寮・日付は apply で見る）。CACHE_SECONDS の間は読み直さない。"""
    if not enabled(settings):
        return []
    cfg = settings["location_rules"]
    sid, sheet = str(cfg["spreadsheet_id"]).strip(), str(cfg.get("sheet") or SHEET)
    hit = _cache.get((sid, sheet))
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        rules = hit[1]
    else:
        try:
            import gspread
            try:
                from gspread.http_client import BackOffHTTPClient
                gc = gspread.service_account(filename=str(config.ROOT / settings["service_account_file"]),
                                             http_client=BackOffHTTPClient)
            except ImportError:
                gc = gspread.service_account(filename=str(config.ROOT / settings["service_account_file"]))
            values = gc.open_by_key(sid).worksheet(sheet).get_all_values()
        except Exception as e:
            raise RuntimeError(f"「{sheet}」シートを読めませんでした：{e}。勤務地のルールを守れないので、作るのをやめました") from e
        rules, bad = parse(values)
        for b in bad:
            log(f"⚠️「{sheet}」の {b}。この行は使いません")
        _cache[(sid, sheet)] = (time.time(), rules)
    return [r for r in rules if not r.tool or r.tool == "両方" or tool.lower() in r.tool.lower()]


def matches(place: str, pref: str, city: str) -> bool:
    """「青森」「青森県」「広島県廿日市市」「廿日市市」のどれでも当たる（「京都」が「東京都」に当たったりはしない）。"""
    full, c = _norm(pref) + _norm(city), _norm(city)
    return full.startswith(place) or (bool(c) and c.startswith(place))


def active(rules: list[Rule], company: str, commute: str, day: date) -> list[Rule]:
    return [r for r in rules
            if (r.company == company or r.company in company)
            and (not r.commute or r.commute == "両方" or not commute or r.commute == commute)
            and (r.start is None or r.start <= day) and (r.end is None or day <= r.end)]


def apply(rules: list[Rule], locations: list, company: str, commute: str, day: date | None = None,
          key=lambda loc: (loc[0], loc[1])) -> tuple[list, list[str]]:
    """勤務地にルールを当てはめる。(残った勤務地, 説明)。全部外れたら ValueError。key は勤務地 → (都道府県, 市区町村)。"""
    day = day or date.today()
    act = active(rules, company, commute, day)
    if not act:
        return locations, []
    notes = []
    only = [r for r in act if r.kind == ONLY]
    out = locations
    if only:
        places = [p for r in only for p in r.places]
        out = [l for l in out if any(matches(p, *key(l)) for p in places)]
        notes.append(f"勤務地ルール（{'・'.join(str(r.row) for r in only)}行目）：{'、'.join(places)} だけで作ります")
    excl = [r for r in act if r.kind == EXCLUDE]
    if excl:
        places = [p for r in excl for p in r.places]
        before = len(out)
        out = [l for l in out if not any(matches(p, *key(l)) for p in places)]
        notes.append(f"勤務地ルール（{'・'.join(str(r.row) for r in excl)}行目）：{'、'.join(places)} を外しました（{before - len(out)}か所）")
    if not out:
        raise ValueError(f"勤務地ルールを当てはめたら、{company} で使える勤務地が無くなりました（{' / '.join(notes)}）。"
                         f"「{SHEET}」シートを確認してください")
    return out, notes
