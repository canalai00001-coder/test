"""募集番号の続きを探す・空いているか確かめる（numbering.py。ヒトマネの検索は前方一致）。"""
import unittest

from hitomane_agent import numbering as n


def prefix_search(codes):
    """ヒトマネと同じ前方一致の検索。呼んだ検索語を覚える。"""
    calls = []

    def exists(word):
        calls.append(word)
        return any(c.startswith(word) for c in codes)

    def search(word):
        calls.append(word)
        hit = [c for c in codes if c.startswith(word)]
        return len(hit), (hit if len(hit) <= n.READ_LIMIT else None)
    return exists, search, calls


class TestFindLast(unittest.TestCase):
    def test_bowery(self):
        # 2026-12-01 の Bowery：Bow1〜Bow28648（「Bow2864」で Bow2864・Bow28640〜28648 が出る）
        codes = [f"Bow{i}" for i in range(1, 28649)]
        exists, _, calls = prefix_search(codes)
        self.assertEqual(n.find_last("Bow", exists), 28648)
        self.assertLess(len(calls), 30)  # 検索は数十回まで

    def test_other_stems_are_ignored(self):
        codes = [f"Grit{i}" for i in range(100000, 149917)] + ["GritTest001", "GritTest014"]
        exists, _, _ = prefix_search(codes)
        self.assertEqual(n.find_last("Grit1", exists), 49916)  # 「Grit1」のあとの数
        self.assertEqual(n.find_last("Grit", exists), 149916)

    def test_small_and_none(self):
        exists, _, _ = prefix_search(["A1", "A2", "A3"])
        self.assertEqual(n.find_last("A", exists), 3)
        exists, _, _ = prefix_search(["B1"])
        self.assertIsNone(n.find_last("A", exists))

    def test_split(self):
        self.assertEqual(n.split("Bow28648"), ("Bow", "28648"))
        self.assertEqual(n.split("canalbenefits000199"), ("canalbenefits", "000199"))
        with self.assertRaises(n.NumberingError):
            n.split("abc")


class TestCover(unittest.TestCase):
    def test_cover_is_exact(self):
        for a, b in ((28649, 36648), (28649, 29348), (10000, 99999), (5, 5), (120, 129)):
            words = n.cover(a, b)
            got = sorted(x for x in range(a - 50 if a > 60 else a, b + 51)
                         if len(str(x)) == len(str(a)) and any(str(x).startswith(w) for w in words))
            self.assertEqual(got, list(range(a, b + 1)), (a, b, words))
        self.assertEqual(n.cover(28649, 28700), ["28649", "2865", "2866", "2867", "2868", "2869", "28700"])


class TestInUse(unittest.TestCase):
    def test_free(self):
        _, search, calls = prefix_search([f"Bow{i}" for i in range(1, 28649)])
        self.assertEqual(n.in_use([f"Bow{i}" for i in range(28649, 29349)], search), [])
        self.assertEqual(len(calls), 8)  # 最初・100件おき・最後

    def test_taken_from_the_start(self):
        # 覚えていた続きのあとに、手作業で入れた原稿がある（同じ番号から始まる）
        _, search, _ = prefix_search([f"Bow{i}" for i in range(1, 28700)])
        self.assertEqual(n.in_use([f"Bow{i}" for i in range(28649, 29349)], search), ["Bow28649"])

    def test_shorter_codes_are_not_a_conflict(self):
        # 「Bow2865」で検索すると4桁の Bow2865 も出るが、番号そのものを検索するので重ならない
        _, search, _ = prefix_search(["Bow2865", "Bow287", "Bow2870"])
        self.assertEqual(n.in_use([f"Bow{i}" for i in range(28650, 28800)], search), [])

    def test_samples(self):
        self.assertEqual(n.samples(["A5", "A6", "A7"]), ["A5", "A7"])
        self.assertEqual(n.samples(["CB000199", "CB000200"]), ["CB000199", "CB000200"])  # 0 で始まる桁もそのまま


if __name__ == "__main__":
    unittest.main()
