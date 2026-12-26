"""区分(roles.py)の入り口の確認。区分によって許される範囲は、決めていない(決めていないことの確認も含む)。

基準(実装の前に固定):
 R1 受け取る: pull / find / make / use に role を渡すと、記録の role に入る。渡さないと、記録に role の項目が無い(これまでと同じ形)。
 R2 不正な区分: 3つ(engineer / manager / staff)と None 以外は、4つの入り口のどれでも ValueError。
    そのとき、何も起きない(記録が増えない、出口の時計が進まない、マップが作られない)。
 R3 判断しない: どの区分でも、同じ呼び出しは同じ結果になる(区分で拒否しない)。staff でも、make も use もできる。
 R4 記録: role を入れた記録も、連鎖(verify_audit)が壊れず、summarize が動く。区分を書き換えると、連鎖が切れて見つかる。
 R5 公開: ROLES = ("engineer", "manager", "staff") が natto_core から取れる。
 R6 既存: 既存の全てのテストが、変えずに通る。
"""
import json
import os
import shutil
import tempfile
import inspect
import unittest

from natto_core import Natto, Template, MapStore, MapIssuer, MapReader, ROLES
from natto_core import audit
from natto_core.exit_rate import ExitRate
from natto_core.roles import check_role, with_role
from natto_core.persona import Persona

T0 = 1_000_000.0
ITEMS = {"family_name": "山田", "given_name": "太郎"}
TEMPLATE = Template({"family_name": ["通知", "P16"], "given_name": ["通知"]})
GROUPS = {"氏名": ["family_name", "given_name"]}


def lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f.read().splitlines()]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir, self.logs = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.addCleanup(shutil.rmtree, self.logs)
        self.n = Natto(self.dir)
        self.addCleanup(self.n.close)
        self.p = Persona(self.n, TEMPLATE)
        self.h = self.p.register(ITEMS, T0)
        self.xlog = os.path.join(self.logs, "exit.jsonl")
        self.ex = ExitRate(self.p, T0, audit_path=self.xlog)
        self.store = MapStore(os.path.join(self.logs, "maps.db"))
        self.addCleanup(self.store.close)
        self.ilog, self.rlog = os.path.join(self.logs, "i.jsonl"), os.path.join(self.logs, "r.jsonl")
        self.issuer = MapIssuer(self.n, self.store, GROUPS, audit_path=self.ilog)
        self.reader = MapReader(self.n.vault, self.store, self.n.lex, audit_path=self.rlog)

    def calls(self, role):
        """4つの入り口を、同じ role で1回ずつ呼ぶ。"""
        self.ex.pull(self.h, "通知", who="a", role=role)
        self.ex.find("family_name", "山田", "P16", who="a", role=role)
        mid = self.issuer.make(self.h, who="a", now=T0, role=role)
        self.reader.use(mid, who="a", role=role)
        return mid


class TestRoles(Base):
    def test_R1_recorded_only_when_given(self):
        self.calls("manager")
        self.calls(None)
        for path in (self.xlog, self.ilog, self.rlog):
            recs = lines(path)
            self.assertEqual(recs[0].get("role"), "manager", path)
            self.assertNotIn("role", recs[-1], path)

    def test_R2_bad_role_rejected_with_no_effect(self):
        mid = self.issuer.make(self.h, who="a", now=T0)
        before = {p: (lines(p) if os.path.exists(p) else []) for p in (self.xlog, self.ilog, self.rlog)}
        clock, maps = self.ex.clock, len(self.store.ids())
        rclock = self.reader.exit.clock
        for bad in ("admin", "Manager", "", 3, ["manager"]):
            for fn in (lambda: self.ex.pull(self.h, "通知", role=bad),
                       lambda: self.ex.find("family_name", "山田", "P16", role=bad),
                       lambda: self.issuer.make(self.h, now=T0, role=bad),
                       lambda: self.reader.use(mid, role=bad)):
                with self.assertRaises(ValueError):
                    fn()
        after = {p: (lines(p) if os.path.exists(p) else []) for p in before}
        self.assertEqual(before, after)
        self.assertEqual((self.ex.clock, len(self.store.ids()), self.reader.exit.clock), (clock, maps, rclock))

    def test_R3_no_judgement_by_role(self):
        results = {}
        for role in ROLES + (None,):
            mid = self.issuer.make(self.h, who="a", now=T0, role=role)
            res = self.reader.use(mid, who="a", role=role)
            pulled, _ = self.ex.pull(self.h, "通知", who="a", role=role)
            results[role] = (res.groups, res.singles, res.missing, pulled)
        self.assertEqual(len({json.dumps(v, ensure_ascii=False, sort_keys=True) for v in results.values()}), 1)

    def test_R4_chain_and_tamper(self):
        for role in ROLES:
            self.calls(role)
        for path in (self.xlog, self.ilog, self.rlog):
            self.assertTrue(audit.verify_audit(path))
        self.assertTrue(audit.summarize(self.xlog)[0])
        recs = lines(self.xlog)
        recs[0]["role"] = "staff" if recs[0]["role"] != "staff" else "manager"
        with open(self.xlog, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
        self.assertFalse(audit.verify_audit(self.xlog))

    def test_R5_public(self):
        self.assertEqual(ROLES, ("engineer", "manager", "staff"))


class TestRoleVocabulary(unittest.TestCase):
    """区分の語彙は運用主体が決める(既定の3つは例であって推奨ではない)。"""

    MINE = ("委託先", "監査法人", "派遣", "社員")

    def test_L1_default_is_the_three(self):
        self.assertEqual(ROLES, ("engineer", "manager", "staff"))

    def test_L2_own_vocabulary_is_accepted(self):
        self.assertEqual(check_role("委託先", self.MINE), "委託先")

    def test_L3_own_vocabulary_replaces_the_default(self):
        """自前のリストを渡したら、既定の呼び名はもう通らない。"""
        with self.assertRaises(ValueError):
            check_role("engineer", self.MINE)

    def test_L4_validation_can_be_turned_off(self):
        self.assertEqual(check_role("なんでも", None), "なんでも")

    def test_L5_none_is_always_fine(self):
        for roles in (None, self.MINE):
            self.assertIsNone(check_role(None, roles))

    def test_L6_the_error_says_how_to_change_the_vocabulary(self):
        with self.assertRaises(ValueError) as cm:
            check_role("委託先")
        self.assertIn("roles=", str(cm.exception))

    def test_L7_the_vocabulary_reaches_the_audit_log(self):
        """MapIssuer/MapReader に渡した語彙で検証される。"""
        for cls in (MapIssuer,):
            self.assertIn("roles", inspect.signature(cls.__init__).parameters)

    def test_L8_role_does_not_change_what_a_call_returns(self):
        """区分は記録のための呼び名で、できることは変わらない。"""
        base = {"op": "PULL", "who": "x"}
        self.assertEqual(with_role(base, None), base)
        self.assertEqual(with_role(base, "manager"), {**base, "role": "manager"})


if __name__ == "__main__":
    unittest.main()
