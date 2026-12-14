import unittest
from types import SimpleNamespace as NS

from hitomane_agent.__main__ import _carry_number


class TestCarryNumber(unittest.TestCase):
    def t(self, prefix="eightbee226635", company="株式会社エイトビィ"):
        return NS(entry_prefix=prefix, company=company)

    def test_failed_first_row_passes_prefix_to_next(self):
        # 会社の最初の行が作れなかったら、その行の先頭番号を次の行で使う（2026-12-14 エイトビィ）
        cont = {}
        _carry_number(cont, self.t(), NS(error="画像が無い"))
        self.assertEqual(cont, {"株式会社エイトビィ": "eightbee226635"})

    def test_no_result_counts_as_failed(self):
        cont = {}
        _carry_number(cont, self.t(), None)
        self.assertEqual(cont["株式会社エイトビィ"], "eightbee226635")

    def test_success_keeps_generated_continuation(self):
        cont = {"株式会社エイトビィ": "eightbee227335"}
        _carry_number(cont, self.t(), NS(error=""))
        self.assertEqual(cont["株式会社エイトビィ"], "eightbee227335")

    def test_failure_does_not_override_existing(self):
        cont = {"株式会社エイトビィ": "eightbee227335"}
        _carry_number(cont, self.t(prefix="eightbee1"), NS(error="x"))
        self.assertEqual(cont["株式会社エイトビィ"], "eightbee227335")

    def test_empty_prefix_does_nothing(self):
        cont = {}
        _carry_number(cont, self.t(prefix=""), NS(error="x"))
        self.assertEqual(cont, {})


if __name__ == "__main__":
    unittest.main()
