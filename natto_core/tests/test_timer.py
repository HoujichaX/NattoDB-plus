"""待ちをタイマーで数える(時間防御)。

時計ではなくタイマーにする狙いは、巻き戻しに対して仕組みとして効かせること。
捨てた salt_log の鎖は、これを買おうとして買えなかった(実測で0.9ミリ秒で巻き戻った)。

基準は走らせる前に固定する:
 Z1 どちらか一方: タイマーをつないだら、呼ぶ側は時刻を渡せない(渡すと ValueError)。
    つながなければ、渡さないと ValueError。両方を許すと、呼ぶ側がタイマーを上書き
    できてしまい、待ちが意味を失う。
 Z2 待ちはタイマーで数える: widen の後、タイマーが WAIT ぶん進むまで効かない。
 Z3 戻らない: タイマーの元(ticker)を巻き戻しても、read() は減らない。
 Z4 止まっている間は進まない: ticker が動かない間は、待ちは明けない。
 Z5 開き直しても0に戻らない: 記録から復元して、待ちが明けていない状態が続く。
 Z6 記録を切ったら: 記録の末尾を削って開き直したとき、巻き戻るかどうかを測る
    (ここが salt_log で買えなかったもの。結果がどちらでも、そのまま書く)。
 Z7 撤回は即時のまま: タイマーをつないでも narrow は待たない。
 Z8 食い違いは記録に残る: 複数の時計を並べたとき、ずれが記録に残る(止めはしない)。
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from natto_core.boxplus import BoxStore, generate_master_key  # noqa: E402
from natto_core import audit  # noqa: E402
from natto_core.clocks import (ClockSet, SystemClock, TimerClock,  # noqa: E402
                               cross_check)
from natto_core.core import WAIT  # noqa: E402

SUB_SLOT_SIZE = 20
SUB_SLOTS_PER_BOX = 12
SYS_T = 1_700_000_000.0   # 並べる時計の原点(base で揃える)


class Ticker:
    """手で進めるタイマーの元。巻き戻しもできる(攻撃側を真似るため)。"""

    def __init__(self, t=0.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds

    def rewind(self, seconds):
        self.t -= seconds


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.mk = generate_master_key()
        self.ticker = Ticker()
        self.timer = TimerClock(ticker=self.ticker)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def store(self, timer=True, **kw):
        st = BoxStore(self.root, master_key=self.mk, sub_slot_size=SUB_SLOT_SIZE,
                      sub_slots_per_box=SUB_SLOTS_PER_BOX,
                      timer=self.timer if timer else None, **kw)
        if "P1" not in st.purposes.names():
            st.register_purpose("P1")
            st.register_purpose("P2")
        return st


class TestTimerWiring(Base):

    def test_Z1_timer_and_explicit_time_are_exclusive(self):
        st = self.store()
        try:
            key = st.put(b"minato", "P1", ["tanaka"])        # 時刻を渡さない
            self.assertIsNotNone(key)
            with self.assertRaises(ValueError) as cm:
                st.put(b"shibuya", "P1", ["tanaka"], now=1_000_000.0)
            self.assertIn("時刻を渡せない", str(cm.exception))
        finally:
            st.close()

    def test_Z1b_without_a_timer_the_time_is_required(self):
        st = self.store(timer=False)
        try:
            with self.assertRaises(ValueError) as cm:
                st.put(b"minato", "P1", ["tanaka"])
            self.assertIn("タイマーをつなぐ", str(cm.exception))
        finally:
            st.close()

    def test_Z7_withdrawing_is_still_immediate(self):
        st = self.store()
        try:
            key = st.put(b"minato", "P1", ["tanaka"])
            self.assertEqual(st.open(key), b"minato")
            st.narrow(key.split(":")[2], "P1")
            self.assertIsNone(st.open(key))                  # 待たずに効く
        finally:
            st.close()


class TestWaitOnTheTimer(Base):

    def widened(self, st):
        key = st.put(b"minato", "P1", ["tanaka"])
        st.widen(key.split(":")[2], "P2")
        return key

    def visible_under_p2(self, st):
        sk = st.issue_search_key("P2")
        return st.search("tanaka", sk)

    def test_Z2_the_wait_is_counted_on_the_timer(self):
        st = self.store()
        try:
            self.widened(st)
            self.assertEqual(self.visible_under_p2(st), [])
            self.ticker.advance(WAIT - 1)
            self.assertEqual(self.visible_under_p2(st), [])   # あと1秒
            self.ticker.advance(2)
            self.assertEqual(len(self.visible_under_p2(st)), 1)
        finally:
            st.close()

    def test_Z3_rewinding_the_ticker_does_not_move_it_back(self):
        st = self.store()
        try:
            self.widened(st)
            self.ticker.advance(WAIT + 1)
            self.assertEqual(len(self.visible_under_p2(st)), 1)
            reached = self.timer.read()
            self.ticker.rewind(WAIT * 10)                     # 大きく巻き戻す
            self.assertEqual(self.timer.read(), reached)      # 減らない
            self.assertEqual(len(self.visible_under_p2(st)), 1)
        finally:
            st.close()

    def test_Z4_a_stopped_timer_does_not_let_the_wait_pass(self):
        """系が止まっている間は待ちが明けない(時計との違い)。"""
        st = self.store()
        try:
            self.widened(st)
            for _ in range(5):
                self.assertEqual(self.visible_under_p2(st), [])   # 進めなければ明けない
        finally:
            st.close()


class TestTimerAcrossRestarts(unittest.TestCase):
    """記録から復元する側(ClockSet が持っている)。"""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.clocks_dir = os.path.join(self.root, "clocks")
        self.mk = generate_master_key()
        self.ticker = Ticker()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def clockset(self):
        return ClockSet(self.clocks_dir,
                        {"timer": TimerClock(ticker=self.ticker, base=SYS_T),
                         "system": SystemClock(source=lambda: SYS_T + self.ticker.t)},
                        select="timer")

    def store(self, cs):
        st = BoxStore(os.path.join(self.root, "db"), master_key=self.mk,
                      sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX,
                      timer=cs)
        if "P1" not in st.purposes.names():
            st.register_purpose("P1")
            st.register_purpose("P2")
        return st

    def test_Z5_reopening_does_not_reset_to_zero(self):
        cs = self.clockset()
        st = self.store(cs)
        key = st.put(b"minato", "P1", ["tanaka"])
        st.widen(key.split(":")[2], "P2")
        self.ticker.advance(WAIT // 2)                        # 半分だけ待つ
        half = cs.read()
        st.close()

        cs2 = self.clockset()                                 # 開き直す
        self.assertGreaterEqual(cs2.read(), half)             # 0 には戻らない
        st2 = self.store(cs2)
        try:
            sk = st2.issue_search_key("P2")
            self.assertEqual(st2.search("tanaka", sk), [])     # まだ明けていない
            self.ticker.advance(WAIT)
            self.assertEqual(len(st2.search("tanaka", sk)), 1)
        finally:
            st2.close()

    def test_Z6_truncating_the_record_is_measured_not_assumed(self):
        """記録の末尾を削って開き直すと、巻き戻るか。結果をそのまま書く。"""
        cs = self.clockset()
        st = self.store(cs)
        key = st.put(b"minato", "P1", ["tanaka"])
        st.widen(key.split(":")[2], "P2")
        self.ticker.advance(WAIT + 1)
        reached = cs.read()
        st.close()

        path = os.path.join(self.clocks_dir, "timer.jsonl")
        lines = open(path, encoding="utf-8").read().splitlines()
        with open(path, "w", encoding="utf-8") as f:           # 末尾を半分削る
            f.write("\n".join(lines[: max(1, len(lines) // 2)]) + "\n")

        cs2 = self.clockset()
        after = cs2.read()
        self.rolled_back = after < reached
        # 事実を固定する: 削った記録から復元すると、タイマーは巻き戻る。
        # TimerClock.read は max(last, base + 経過) なので、base が小さく復元されれば
        # そのぶん戻る。鎖は「合わなくなったこと」を残すが、値は守らない。
        self.assertTrue(self.rolled_back,
                        "記録を削っても巻き戻らなかった(基準の見直しが要る)")
        # 他の時計の記録に残った控えと食い違うので、削ったことは判る
        peers = [json.loads(x) for x in
                 open(os.path.join(self.clocks_dir, "system.jsonl"),
                      encoding="utf-8").read().splitlines()]
        self.assertTrue(any("timer" in p.get("peers", {}) for p in peers))

    def test_Z8_divergence_between_clocks_is_recorded(self):
        cs = self.clockset()
        st = self.store(cs)
        try:
            st.put(b"minato", "P1", ["tanaka"])
            self.ticker.advance(10_000)
            st.put(b"shibuya", "P1", ["suzuki"])
        finally:
            st.close()
        recs = [json.loads(x) for x in
                open(os.path.join(self.clocks_dir, "timer.jsonl"),
                     encoding="utf-8").read().splitlines()]
        self.assertTrue(recs)
        self.assertTrue(all("peers" in r for r in recs))       # 互いの控えを持つ


if __name__ == "__main__":
    unittest.main()


class TestCrossCheck(unittest.TestCase):
    """記録どうしの突き合わせ(報告するだけ。直さない)。

    基準は走らせる前に固定する:
     C1 健全なとき: 食い違いゼロ。
     C2 末尾を削ったとき: 検出する。
     C3 削った後に使っても: 末尾どうしは一致してしまうが、過去を遡って検出する。
     C4 途中の行を書き換えたとき: 鎖が壊れていることを検出する。
     C5 直さない: 呼んでも記録は変わらない。
     C6 どちらの記録が足りないのかを指す。
    """

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.dir = os.path.join(self.root, "clocks")
        self.ticker = Ticker()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def clockset(self):
        # 原点を base で揃える。揃えないと毎回 MISMATCH になり、本物のずれが埋もれる。
        return ClockSet(self.dir, {"timer": TimerClock(ticker=self.ticker, base=SYS_T),
                                   "system": SystemClock(source=lambda: SYS_T + self.ticker.t)},
                        select="timer")

    def run_rounds(self, n=8):
        cs = self.clockset()
        for _ in range(n):
            cs.read()
            self.ticker.advance(100_000)
        return cs

    def path(self, name):
        return os.path.join(self.dir, f"{name}.jsonl")

    def lines(self, name):
        with open(self.path(name), encoding="utf-8") as f:
            return f.read().splitlines()

    def write(self, name, lines):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def check(self):
        return cross_check(self.dir, ("timer", "system"))

    def test_C1_a_sound_record_has_nothing_to_report(self):
        self.run_rounds()
        r = self.check()
        self.assertEqual(r["chain_broken"], [])
        self.assertEqual(r["missing"], [])
        self.assertEqual(r["counts"], {"timer": 8, "system": 8})

    def test_C2_truncation_is_found(self):
        self.run_rounds()
        self.write("timer", self.lines("timer")[:1])
        r = self.check()
        self.assertTrue(r["missing"])
        self.assertEqual(r["chain_broken"], [])          # 残った分の鎖は壊れていない

    def test_C3_truncation_is_found_even_after_the_set_was_used_again(self):
        """削った後に使うと末尾どうしは一致する。それでも過去から見つける。"""
        self.run_rounds()
        self.write("timer", self.lines("timer")[:1])
        cs = self.clockset()
        cs.read()
        cs.read()
        tails_agree = (audit.last_hash(self.path("timer"))
                       == json.loads(self.lines("system")[-1])["peers"]["timer"])
        self.assertTrue(tails_agree)                     # 末尾では見えない
        self.assertTrue(self.check()["missing"])          # 遡れば見える

    def test_C4_a_rewritten_line_breaks_the_chain(self):
        self.run_rounds()
        lines = self.lines("timer")
        rec = json.loads(lines[3])
        rec["t"] = rec["t"] + 999_999                     # 値だけ書き換える
        lines[3] = json.dumps(rec, ensure_ascii=False)
        self.write("timer", lines)
        self.assertIn("timer", self.check()["chain_broken"])

    def test_C5_checking_changes_nothing(self):
        self.run_rounds()
        before = {n: self.lines(n) for n in ("timer", "system")}
        self.check()
        self.check()
        self.assertEqual({n: self.lines(n) for n in ("timer", "system")}, before)

    def test_C6_it_says_which_record_is_short(self):
        self.run_rounds()
        self.write("timer", self.lines("timer")[:1])
        missing = self.check()["missing"]
        self.assertTrue(all(kept == "timer" for _, kept, _, _ in missing))
        self.assertTrue(all(keeper == "system" for keeper, _, _, _ in missing))


class TestDrift(unittest.TestCase):
    """進み方のずれ(DRIFT)。絶対値のずれ(MISMATCH)とは別に見る。

    基準は走らせる前に固定する:
     D1 揃っている時計どうしでは DRIFT は出ない(base で原点を揃えた場合)。
     D2 進み方が違うと、絶対値の差が許容内でも、その回に DRIFT が出る。
     D3 一度ずらしただけなら、その回に出て、次の回からは出ない(ずれが固定されるため)。
     D4 開き直した直後の1回目は比べない(止まっていたタイマーと進んだ時刻は必ずずれる)。
     D5 絶対値の比較はそのまま(MISMATCH の出方は変わらない)。
     D6 台帳の mismatches は変わらない: DRIFT の行は台帳に入らない。台帳の mismatches は
     READ の行だけから計算されるので、「値の差が許容を超えた回」と過不足なく一致する。
     (なお build_ledger は、作るときに自分で read() を1回行う。)
    """

    T0 = 1_700_000_000.0

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.dir = os.path.join(self.root, "clocks")
        self.sysv = [self.T0]
        self.tick = [0.0]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def clockset(self, **kw):
        return ClockSet(self.dir,
                        {"sys": SystemClock(lambda: self.sysv[0]),
                         "timer": TimerClock(lambda: self.tick[0], base=self.T0)},
                        select="timer", **kw)

    def ops(self, name, op):
        with open(os.path.join(self.dir, f"{name}.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f.read().splitlines()
                    if json.loads(x)["op"] == op]

    def advance_both(self, seconds):
        self.sysv[0] += seconds
        self.tick[0] += seconds

    def test_D1_aligned_clocks_do_not_drift(self):
        cs = self.clockset()
        for _ in range(5):
            cs.read()
            self.advance_both(100)
        self.assertEqual(self.ops("timer", "DRIFT"), [])
        self.assertEqual(self.ops("timer", "MISMATCH"), [])

    def test_D2_a_different_rate_is_caught_while_the_gap_is_still_small(self):
        """速さが違うだけで、値の差はまだ許容内——絶対値の比較では気づけない状態。"""
        cs = self.clockset(tolerance=100.0, drift_tolerance=1.0)
        cs.read()
        self.sysv[0] += 10          # 機械の時刻は10秒進む
        self.tick[0] += 5           # タイマーは5秒ぶんしか進まない
        cs.read()
        drifts = self.ops("timer", "DRIFT")
        self.assertEqual(len(drifts), 1)
        self.assertAlmostEqual(drifts[0]["drift"], 5.0)
        self.assertEqual(self.ops("timer", "MISMATCH"), [])   # 値の差は許容内のまま

    def test_D3_a_one_time_shift_shows_once(self):
        cs = self.clockset(tolerance=100.0, drift_tolerance=1.0)
        cs.read()
        self.advance_both(10)
        self.sysv[0] += 50          # 一度だけずらす
        cs.read()
        self.assertEqual(len(self.ops("timer", "DRIFT")), 1)
        self.advance_both(10)       # 以後は同じ速さ
        cs.read()
        self.assertEqual(len(self.ops("timer", "DRIFT")), 1)   # 増えない

    def test_D4_the_first_read_after_reopening_is_not_compared(self):
        cs = self.clockset(tolerance=10**9, drift_tolerance=1.0)
        cs.read()
        self.advance_both(100)
        cs.read()
        before = len(self.ops("timer", "DRIFT"))
        self.sysv[0] += 86_400      # 止まっている間に機械の時刻だけ1日進む
        cs2 = self.clockset(tolerance=10**9, drift_tolerance=1.0)
        cs2.read()                  # 開き直して1回目
        self.assertEqual(len(self.ops("timer", "DRIFT")), before)
        self.advance_both(100)
        cs2.read()                  # 2回目からは比べる
        self.assertEqual(len(self.ops("timer", "DRIFT")), before)

    def test_D5_the_absolute_check_is_unchanged(self):
        cs = self.clockset(tolerance=1.0)
        cs.read()
        self.advance_both(10)
        self.sysv[0] += 100         # 許容を大きく超えてずらす
        cs.read()
        self.assertEqual(len(self.ops("timer", "MISMATCH")), 1)
        self.assertGreater(self.ops("timer", "MISMATCH")[0]["spread"], 99)

    def test_D6_the_ledger_is_unaffected(self):
        from natto_core.clocks import build_ledger
        cs = self.clockset(tolerance=1.0, drift_tolerance=1.0)
        cs.read()
        self.advance_both(10)
        self.sysv[0] += 100
        cs.read()
        self.advance_both(10)
        cs.read()
        led = build_ledger(cs, os.path.join(self.dir, "ledger.json"))
        body = led.get("body", led)

        # DRIFT は実際に書かれている(台帳に入らないことを確かめる前提)
        self.assertTrue(self.ops("timer", "DRIFT"))
        # 台帳の mismatches は、READ の行で値の差が許容を超えた回と過不足なく一致する
        rounds = {}
        for name in ("sys", "timer"):
            for rec in self.ops(name, "READ"):
                rounds.setdefault(rec["r"], {})[name] = rec["t"]
        expected = sorted(r for r, v in rounds.items()
                          if len(v) > 1 and max(v.values()) - min(v.values()) > cs.tol)
        self.assertEqual(sorted(m["r"] for m in body["mismatches"]), expected)
        drift_rounds = {rec["r"] for rec in self.ops("timer", "DRIFT")}
        self.assertTrue(drift_rounds)
        # DRIFT だけの回が mismatches に紛れ込んでいない
        only_drift = drift_rounds - set(expected)
        self.assertFalse(only_drift & {m["r"] for m in body["mismatches"]})
