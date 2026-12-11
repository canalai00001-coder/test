"""土台のブックを開く。総合土台（いくつもの土台を1冊にまとめ、シート名の頭に「H通常_」「H施策_」「H分類_」を
付けたブック）のときは、その頭のシートだけを、頭を外した名前で見せる（生成の作りは今までのまま使える）。

settings.json の base_books：
  "通常" / "施策" / "分類" ごとに "ID" か "ID#頭の文字"（例 "1Vfq…#H通常_"）。無ければ今までの土台。
"""
from types import SimpleNamespace

DEFAULTS = {
    "通常": "1fTDLsTOIcf-JONthvU-60rWqUVSF6mkvK2HmYcSb3CI",  # ＜土台＞ヒトマネ（HM_BASE_SPREADSHEET_ID）
    "施策": "1GVHb8nFdDmbAb8GPX0NYK58QRopGslhnObTTolSuLbY",  # ＜土台/施策用＞
    "分類": "1zEqxa29LbRbMBV0jPy-O2Yj-6VeiUSOdj54qGGz5jkY",  # ＜ヒトマネ＞重め軽め職種分類
}


def split_id(spreadsheet_id: str) -> tuple[str, str]:
    sid, _, prefix = str(spreadsheet_id or "").partition("#")
    return sid.strip(), prefix


def book_id(settings: dict, kind: str) -> str:
    """"ID" か "ID#頭の文字"。"""
    return str((settings.get("base_books") or {}).get(kind) or DEFAULTS[kind])


def uses_combined(settings: dict) -> bool:
    """どれかの土台を総合土台（頭の文字つき）から読むか。"""
    return any(split_id(book_id(settings, k))[1] for k in DEFAULTS)


def open_book(client, settings: dict, kind: str):
    sid, prefix = split_id(book_id(settings, kind))
    book = client.open_by_key(sid)
    return PrefixedBook(book, prefix) if prefix else book


def _quote(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _split_range(a1: str) -> tuple[str, str]:
    """"'シート名'!A2:F" / "'シート名'" / "シート名!A1" を (シート名, "!A2:F") に分ける。"""
    if a1.startswith("'"):
        i, name = 1, []
        while i < len(a1):
            if a1[i] == "'":
                if a1[i + 1:i + 2] == "'":
                    name.append("'")
                    i += 2
                    continue
                return "".join(name), a1[i + 1:]
            name.append(a1[i])
            i += 1
        return "".join(name), ""
    name, bang, rest = a1.partition("!")
    return name, bang + rest


class PrefixedBook:
    """頭の文字のシートだけを、頭を外した名前で見せる（読むだけ）。"""

    def __init__(self, book, prefix: str):
        self.book, self.prefix = book, prefix
        self.id = getattr(book, "id", "")

    def worksheets(self):
        p = self.prefix
        return [SimpleNamespace(title=w.title[len(p):], id=w.id) for w in self.book.worksheets() if w.title.startswith(p)]

    def _to_real(self, a1: str) -> str:
        name, rest = _split_range(a1)
        return _quote(self.prefix + name) + rest

    def _to_view(self, a1: str) -> str:
        name, rest = _split_range(a1)
        if name.startswith(self.prefix):
            name = name[len(self.prefix):]
        return _quote(name) + rest

    def values_batch_get(self, ranges, params=None):
        res = self.book.values_batch_get([self._to_real(r) for r in ranges], params=params)
        for vr in res.get("valueRanges", []):
            if "range" in vr:
                vr["range"] = self._to_view(vr["range"])
        return res

    def values_get(self, a1, params=None):
        res = self.book.values_get(self._to_real(a1), params=params)
        if "range" in res:
            res["range"] = self._to_view(res["range"])
        return res
