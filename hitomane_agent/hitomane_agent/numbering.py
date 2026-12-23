"""募集番号の続きをヒトマネで探す／これから使う募集番号がヒトマネにもう無いか確かめる（2026-12-01）。

手作業から移ってきた会社は、ツールが前回の続きを覚えていない。入稿予定表の「募集番号の先頭」が空なら、
ヒトマネの募集管理を募集番号で検索して最後の番号を探し、その続きから振る。

ヒトマネの募集番号の検索は前方一致（2026-12-01 に Bowery で確認：「Bow2864」→ Bow2864・Bow28640〜Bow28648 の10件）。
  1. 桁数：Bow1, Bow10, Bow100 … と検索して、何かある最後の桁数を決める
  2. その桁数の中で、「検索して何かある」最大の数を二分探索で探す
  3. 取り下げで途中が抜けていると 2 は抜けの手前で止まる（2026-12-01 の GritMate で Grit125482 になった）ので、
     その先にまだ番号が無いか、上の桁から件数を見て確かめる
で最後の番号を出す。検索は1回 2〜4秒、30〜60回。

上書きの確認：これから使う番号の最初・最後と100件おきを検索し、同じ番号が1件でもあれば止める
（同じ募集番号で取り込むと、既存の原稿が上書きされるため）。
ここは画面に触らない計算だけ。検索そのものは uploader.HitomaneUploader が渡す。
"""
import re

READ_LIMIT = 5  # 検索で出た件数がこれ以下なら、原稿を開いて募集番号を読む（多ければ、それだけで「ある」とみなす）


class NumberingError(Exception):
    pass


def split(code: str) -> tuple[str, str]:
    """募集番号を (文字の部分, 数字の部分) に分ける。Bow28648 → ("Bow", "28648")。"""
    m = re.fullmatch(r"(.*?)(\d+)", str(code or "").strip())
    if not m:
        raise NumberingError(f"募集番号「{code}」の最後が数字ではありません")
    return m.group(1), m.group(2)


def find_last(stem: str, count) -> int | None:
    """count(検索語) が「その語で始まる募集番号の件数」を返すとき、stem のあとの数の最大を返す（無ければ None）。"""
    seen = {}
    raw = count

    def count(w):  # 同じ検索語は1回だけ検索する
        if w not in seen:
            seen[w] = raw(w)
        return seen[w]

    def exists(w):
        return count(w) > 0

    if not exists(stem + "1") and not any(exists(stem + str(d)) for d in range(2, 10)):
        return None
    width = 1
    while width < 12 and exists(stem + "1" + "0" * width):
        width += 1
    lo, hi = 10 ** (width - 1), 10 ** width - 1
    # 1・10・100… だけで桁数を決めると、本体の番号より短く見誤ることがある。上の数字から、続きのある いちばん大きい
    # 数字をたどった番号のほうが長ければ、そちらの桁数を使う。
    #   エイトビィ（2026-12-14）：eightbee22xxxx だけで 1 で始まる番号が無く、「eightbee2」と答えた
    #   Y Gift（2026-12-22）：ygift1… は少しあるが ygift10… が無く、本体の ygift2xxxxx を見落として「ygift2」と答えた
    top = _greedy_top(stem, exists)
    if not exists(stem + str(lo)) or len(top) > width:
        if not top:
            return None
        if len(top) <= width:
            return int(top)
        width, lo = len(top), 10 ** (len(top) - 1) - 1  # 二分探索はせず、下の「上の桁から確かめる」で探す
    else:
        while lo < hi:  # まず二分探索（番号が切れ目なく続いていれば、これが最後）
            mid = (lo + hi + 1) // 2
            if exists(stem + str(mid)):
                lo = mid
            else:
                hi = mid - 1

    # 取り下げで途中が抜けていると二分探索は抜けの手前で止まるので、その先にまだ無いか確かめる。
    # 上の桁から、その桁数の番号がある いちばん大きい数字を選んでいく。
    # 前方一致なので「Bow9」には4桁の Bow9・Bow90〜Bow9999 も入る。桁の少ない番号が全部そろっている会社
    # （Bow9999 がある）は、その分を件数から引いて、5桁の番号があるかを見る。
    short_all = width > 1 and exists(stem + "9" * (width - 1))

    def has_full(p: str) -> bool:
        shorter = (10 ** (width - len(p)) - 1) // 9 if short_all else 0
        return count(stem + p) > shorter

    def descend(p: str) -> str | None:
        if len(p) == width:
            return p
        for d in range(9, -1, -1):
            q = p + str(d)
            if q == "0" or int(q + "9" * (width - len(q))) <= lo:
                break  # ここから下の数字は、二分探索で見つけた番号より大きくならない
            if has_full(q):
                got = descend(q)
                if got is not None:
                    return got
        return None

    got = descend("")
    if got is not None:
        return int(got)
    return lo if lo >= 10 ** (width - 1) else None


def _greedy_top(stem: str, exists) -> str:
    """stem のあとに、上の桁から「続きのある いちばん大きい数字」を足していった数字の列（いちばん長く続くもの）。"""
    p = ""
    while len(p) < 12:
        for d in range(9, -1, -1):
            if not p and d == 0:
                continue
            if exists(stem + p + str(d)):
                p += str(d)
                break
        else:
            break
    return p


def cover(a: int, b: int) -> list[str]:
    """a〜b（同じ桁数）の数をちょうど覆う、いちばん少ない前方一致の検索語（数字の部分）。28649〜28700 → 28649, 2865〜2869, 2870〜2869…"""
    if len(str(a)) != len(str(b)) or a > b:
        raise NumberingError(f"{a}〜{b} は同じ桁数の範囲ではありません")
    width = len(str(a))
    out = []
    n = a
    while n <= b:
        size = 1
        while n % (size * 10) == 0 and n + size * 10 - 1 <= b and size * 10 <= 10 ** (width - 1):
            size *= 10
        keep = width - len(str(size)) + 1
        out.append(str(n)[:keep])
        n += size
    return out


def ranges(codes: list[str]) -> list[tuple[str, int, int, int]]:
    """原稿の募集番号を (文字の部分, 最初の数, 最後の数, 桁数) にまとめる（桁数が変わるところでは分ける）。"""
    groups: dict[tuple[str, int], list[int]] = {}
    for c in codes:
        if not str(c or "").strip():
            continue
        stem, digits = split(c)
        groups.setdefault((stem, len(digits)), []).append(int(digits))
    return [(stem, min(ns), max(ns), width) for (stem, width), ns in sorted(groups.items())]


SAMPLE_EVERY = 100  # 上書きの確認で、何件おきに確かめるか


def samples(codes: list[str]) -> list[str]:
    """上書きの確認で検索する募集番号：桁のまとまりごとに、最初・最後と SAMPLE_EVERY 件おき。"""
    out = []
    for stem, a, b, width in ranges(codes):
        nums = list(range(a, b + 1, SAMPLE_EVERY)) + [b]
        out += [stem + str(x).zfill(width) for x in dict.fromkeys(nums)]
    return out


def in_use(codes: list[str], search) -> list[str]:
    """codes のうち、ヒトマネにすでにある募集番号（例を最大5つ）。

    検索は前方一致なので、短い検索語（「Bow287」）だと桁の少ない Bow287・Bow2870 なども出てしまう。そこで、
    これから使う番号そのもの（最初・最後と100件おき）を検索し、同じ番号が出たら「ある」とする（抜き取りの確認）。
    手作業で続きを入れていた、のような重なりは最初の番号から始まるので、これで見つかる。
    search(検索語) は (件数, 読めた募集番号の一覧 or None) を返す。件数が READ_LIMIT より多いときは None でよい。"""
    found = []
    for code in samples(codes):
        count, read = search(code)
        if count and (read is None or code in read):
            found.append(code)
            if len(found) >= 5:
                break
    return found
