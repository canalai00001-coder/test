"""入稿予定表を会社ごとに同時に入稿する（__main__._run_by_company）。ヒトマネには接続しない。"""
import io
import threading
import time
import unittest
from types import SimpleNamespace

from hitomane_agent import __main__ as m


def rows(spec):
    return [SimpleNamespace(row=r, company=c) for r, c in spec]


class TestRunByCompany(unittest.TestCase):
    def test_same_company_in_order_and_companies_at_once(self):
        targets = rows([(14, "A"), (15, "A"), (30, "B"), (31, "B"), (38, "C")])
        seen, running, peak, lock = [], set(), [0], threading.Lock()

        def one_row(p):
            with lock:
                running.add(p.company)
                peak[0] = max(peak[0], len(running))
            time.sleep(0.05)
            with lock:
                running.discard(p.company)
                seen.append(p.row)
            return p.row != 31

        failed = m._run_by_company(targets, one_row, 4)
        self.assertEqual(failed, 1)
        self.assertGreaterEqual(peak[0], 2)  # 会社が違えば同時に動く
        self.assertLess(seen.index(14), seen.index(15))  # 同じ会社は上の行から順に
        self.assertLess(seen.index(30), seen.index(31))

    def test_parallel_1_is_one_by_one(self):
        seen = []
        m._run_by_company(rows([(2, "A"), (3, "B"), (4, "A")]), lambda p: seen.append(p.row) or True, 1)
        self.assertEqual(seen, [2, 3, 4])

    def test_error_in_one_company_does_not_stop_others(self):
        seen = []

        def one_row(p):
            if p.company == "A":
                raise RuntimeError("ブラウザが落ちた")
            seen.append(p.row)
            return True
        self.assertEqual(m._run_by_company(rows([(2, "A"), (3, "A"), (4, "B")]), one_row, 4), 2)
        self.assertEqual(seen, [4])

    def test_parallel_setting(self):
        self.assertEqual(m._parallel(SimpleNamespace(parallel=None), {"hitomane": {}}), 4)
        self.assertEqual(m._parallel(SimpleNamespace(parallel=None), {"hitomane": {"parallel": 2}}), 2)
        self.assertEqual(m._parallel(SimpleNamespace(parallel=1), {"hitomane": {"parallel": 3}}), 1)


class TestPrefixedOut(unittest.TestCase):
    def test_each_thread_has_its_own_prefix(self):
        buf = io.StringIO()
        out = m._PrefixedOut(buf)

        def work(name):
            out.set(f"[{name}] ")
            out.write("取り込み中")
            out.write("です\n\n終わり\n")
        ts = [threading.Thread(target=work, args=(n,)) for n in ("A社", "B社")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        lines = buf.getvalue().splitlines()
        self.assertIn("[A社] 取り込み中です", lines)
        self.assertIn("[B社] 終わり", lines)
        self.assertNotIn("[A社] ", lines)  # 空行には付けない
        out.write("頭なし\n")
        self.assertTrue(buf.getvalue().endswith("頭なし\n"))


if __name__ == "__main__":
    unittest.main()
