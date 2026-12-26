"""人数を変える仕組み(scale_check.py)の確認。

基準(実装の前に固定):
 N1 make_people_n: ちょうど n 人、ref は重ならない、同じ (n, seed) なら同じ、n=100 は make_people_e(seed) と同一、
    n=0・負・小数は ValueError。n=250 は、先頭100人が n=100 と同じ。
 N2 入口: 30人で、check の合否つきの項目が全部通り、main が 0 を返す。人数が4未満は、2を返す(何も走らせない)。
 N3 検出力: マップの使う側が値を1つ落とす偽物にすると、S1 が外れ、main は 1 を返す。
 N4 再現(--people 1000 の数字に戻ること)は、時間がかかるので、このテストには入れない。手で走らせる。
 N5 make_company_n: N1と同じ基準を、会社モデル(test_company100.py)側で確かめる。
 N6 入口(本体側): 30人で、check_core の合否つきの項目が全部通る。
 N7 検出力(本体側): 用途の糸(pull)が値を1つ落とす偽物にすると、T1 が外れる。
"""
import io
import contextlib
import unittest
from unittest import mock

import scale_check
import test_company100 as company
from test_blob import make_people_e


class TestGenerator(unittest.TestCase):
    def test_N1_count_unique_deterministic(self):
        for n in (1, 7, 100, 101, 250):
            p = scale_check.make_people_n(n)
            self.assertEqual(len(p), n)
        self.assertEqual(scale_check.make_people_n(100), make_people_e(seed=1))
        a, b = scale_check.make_people_n(250), scale_check.make_people_n(250)
        self.assertEqual(a, b)
        first = scale_check.make_people_n(100)
        self.assertEqual({r: a[r] for r in first}, first)
        self.assertNotEqual(scale_check.make_people_n(5, seed=1), scale_check.make_people_n(5, seed=2))
        for bad in (0, -3, 2.5, "10"):
            with self.assertRaises(ValueError):
                scale_check.make_people_n(bad)


class TestCoreGenerator(unittest.TestCase):
    def test_N5_make_company_n_count_unique_deterministic(self):
        for n in (1, 7, 100, 101, 250):
            p = scale_check.make_company_n(n)
            self.assertEqual(len(p), n)
        self.assertEqual(scale_check.make_company_n(100), company.make_people(seed=1))
        a, b = scale_check.make_company_n(250), scale_check.make_company_n(250)
        self.assertEqual(a, b)
        first = scale_check.make_company_n(100)
        self.assertEqual({r: a[r] for r in first}, first)
        self.assertNotEqual(scale_check.make_company_n(5, seed=1), scale_check.make_company_n(5, seed=2))
        for bad in (0, -3, 2.5, "10"):
            with self.assertRaises(ValueError):
                scale_check.make_company_n(bad)


class TestCoreEntry(unittest.TestCase):
    def test_N6_all_pass(self):
        res = scale_check.check_core(30)
        judged = [(name, ok) for name, ok, _ in res if ok is not None]
        self.assertEqual([n for n, ok in judged if not ok], [])
        self.assertGreaterEqual(len(judged), 6)

    def test_N7_checker_has_teeth(self):
        class Faulty(scale_check.Natto):
            def pull(self, ref, purpose, now):
                res = super().pull(ref, purpose, now)
                if res:
                    res = dict(res)
                    res.pop(next(iter(res)))
                return res
        with mock.patch.object(scale_check, "Natto", Faulty):
            res = scale_check.check_core(12)
        bad = [name for name, ok, _ in res if ok is False]
        self.assertIn("T1 正しさ", bad)


class TestEntry(unittest.TestCase):
    def test_N2_all_pass_and_exit_codes(self):
        res = scale_check.check(30)
        judged = [(name, ok) for name, ok, _ in res if ok is not None]
        self.assertEqual([n for n, ok in judged if not ok], [])
        self.assertGreaterEqual(len(judged), 8)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(scale_check.main(["--people", "30"]), 0)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scale_check.main(["--people", "3"]), 2)
            self.assertEqual(scale_check.main(["--people", "abc"]), 2)

    def test_N3_checker_has_teeth(self):
        class Faulty(scale_check.MapReader):
            def use(self, map_id, who=None):
                res = super().use(map_id, who)
                for g in res.groups.values():
                    for inst in g:
                        if inst:
                            inst.pop(next(iter(inst)))
                            return res
                return res
        buf = io.StringIO()
        with mock.patch.object(scale_check, "MapReader", Faulty), contextlib.redirect_stdout(buf):
            code = scale_check.main(["--people", "12"])
        self.assertEqual(code, 1)
        self.assertIn("S1 正しさ", buf.getvalue().split("外れた:")[1])


if __name__ == "__main__":
    unittest.main()
