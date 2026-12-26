import os
import shutil
import tempfile
import unittest

from dbdump import dump
from natto_core import Natto, Template, WAIT

# 例のアイテム。苗字A 名前B 国X 地方Y 県Z 市区町村C 番地V 建物・部屋Va
ITEMS = {"A": "山田", "B": "太郎", "X": "日本", "Y": "関東", "Z": "東京都",
         "C": "港区", "V": "1-2-3", "Va": "メゾン101"}
ADDR = ["X", "Y", "Z", "C", "V", "Va"]
TEMPLATE = Template({
    "A": ["通知", "名簿", "年賀状", "振込"],
    "B": ["通知", "名簿", "年賀状", "振込"],
    "X": ["通知", "年賀状"],
    "Y": ["通知", "年賀状", "集計"],
    "Z": ["通知", "年賀状", "集計"],
    "C": ["通知", "年賀状"],
    "V": ["通知", "年賀状"],
    "Va": ["通知", "年賀状"],
})
T0 = 1_000_000


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.n = Natto(self.dir)
        self.n.put("p1", ITEMS, TEMPLATE, T0)

    def tearDown(self):
        self.n.close()
        shutil.rmtree(self.dir)

    def pull(self, purpose, now=T0, ref="p1"):
        return {k: v[0] for k, v in self.n.pull(ref, purpose, now).items()}


class TestPull(Base):
    def test_notice_gets_name_and_full_address(self):
        self.assertEqual(self.pull("通知"), ITEMS)

    def test_roster_gets_name_only(self):
        self.assertEqual(self.pull("名簿"), {"A": "山田", "B": "太郎"})

    def test_summary_gets_region_and_pref_only(self):
        self.assertEqual(self.pull("集計"), {"Y": "関東", "Z": "東京都"})

    def test_unknown_purpose_gets_nothing(self):
        self.assertEqual(self.pull("存在しない用途"), {})

    def test_unknown_person_gets_nothing(self):
        self.assertEqual(self.pull("通知", ref="nobody"), {})

    def test_persons_are_separate(self):
        self.n.put("p2", {"A": "佐藤", "B": "花子"}, TEMPLATE, T0)
        self.assertEqual(self.pull("名簿", ref="p2"), {"A": "佐藤", "B": "花子"})
        self.assertEqual(self.pull("名簿"), {"A": "山田", "B": "太郎"})

    def test_kind_not_in_template_is_refused(self):
        with self.assertRaises(KeyError):
            self.n.put("p3", {"Q": "x"}, TEMPLATE, T0)

    def test_multiple_values_of_one_kind(self):
        self.n.put("p4", {"A": ["山田", "山口"]}, TEMPLATE, T0)
        self.assertEqual(self.n.pull("p4", "名簿", T0), {"A": ["山田", "山口"]})


class TestBothSides(Base):
    """リンクとアイテムの両方に同じ記号が要る。"""

    def test_widen_vault_only_does_not_connect(self):
        self.n.widen("p1", "A", "新用途", T0, side="vault")
        self.assertEqual(self.pull("新用途", now=T0 + WAIT + 1), {})

    def test_widen_linker_only_does_not_connect(self):
        self.n.widen("p1", "A", "新用途", T0, side="linker")
        self.assertEqual(self.pull("新用途", now=T0 + WAIT + 1), {})

    def test_widen_both_connects_after_wait(self):
        self.n.widen("p1", "A", "新用途", T0)
        self.assertEqual(self.pull("新用途", now=T0 + WAIT + 1), {"A": "山田"})

    def test_removing_anchor_from_vault_side_alone_disconnects(self):
        sym = self.n.lex.symbol("名簿")
        for token, in self.n.vault.db.execute("SELECT token FROM items").fetchall():
            v, a = self.n.vault.get(token)
            self.n.vault.set_anchors(token, [x for x in a if x[0] != sym])
        self.assertEqual(self.pull("名簿"), {})
        self.assertEqual(self.pull("通知")["A"], "山田")

    def test_removing_anchor_from_linker_side_alone_disconnects(self):
        sym = self.n.lex.symbol("名簿")
        for k, seq, token, la in list(self.n.linker.rows("p1")):
            self.n.linker.set_anchors("p1", k, seq, [x for x in la if x[0] != sym])
        self.assertEqual(self.pull("名簿"), {})


class TestNarrowWiden(Base):
    def test_narrow_is_immediate(self):
        self.n.narrow("p1", "Va", "年賀状")
        got = self.pull("年賀状")
        self.assertNotIn("Va", got)
        self.assertIn("V", got)

    def test_revoke_removes_purpose_from_all_beans(self):
        self.n.revoke("p1", "年賀状")
        self.assertEqual(self.pull("年賀状"), {})
        self.assertEqual(self.pull("通知"), ITEMS)  # 他の用途は残る

    def test_widen_waits(self):
        self.n.widen("p1", "Z", "新用途", T0)
        self.assertEqual(self.pull("新用途", now=T0 + 1), {})
        self.assertEqual(self.pull("新用途", now=T0 + WAIT - 1), {})
        self.assertEqual(self.pull("新用途", now=T0 + WAIT), {"Z": "東京都"})

    def test_widen_only_that_kind(self):
        self.n.widen("p1", "Z", "新用途", T0)
        self.assertEqual(list(self.pull("新用途", now=T0 + WAIT)), ["Z"])

    def test_narrow_cancels_pending_widen(self):
        self.n.widen("p1", "Z", "新用途", T0)
        self.n.narrow("p1", "Z", "新用途")
        self.assertEqual(self.pull("新用途", now=T0 + WAIT + 1), {})


class TestVaultKnowsNothing(Base):
    def _bytes(self):
        self.n.vault.db.commit()
        with open(os.path.join(self.dir, "vault.db"), "rb") as f:
            return f.read()

    def test_no_purpose_names_in_vault(self):
        data = self._bytes()
        for name in ("通知", "名簿", "年賀状", "集計", "振込"):
            self.assertNotIn(name.encode(), data)

    def test_no_ref_or_kind_in_vault(self):
        self.assertNotIn("p1", dump(self.n.vault.db))

    def test_no_purpose_names_in_linker(self):
        self.n.linker.db.commit()
        with open(os.path.join(self.dir, "linker.db"), "rb") as f:
            data = f.read()
        for name in ("通知", "名簿", "年賀状", "集計", "振込"):
            self.assertNotIn(name.encode(), data)

    def test_meaning_only_in_lexicon(self):
        with open(os.path.join(self.dir, "lexicon.json"), encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("通知", txt)

    def test_kind_names_not_in_vault_or_linker(self):
        d = tempfile.mkdtemp()
        n = Natto(d)
        tpl = Template({"phone_head": ["連絡"], "phone_tail": ["連絡"], "account_no": ["振込"]})
        n.put("p1", {"phone_head": "090", "phone_tail": "1234", "account_no": "7654321"}, tpl, T0)
        n.vault.db.commit()
        n.linker.db.commit()
        got = n.pull("p1", "連絡", T0)
        self.assertEqual(got, {"phone_head": ["090"], "phone_tail": ["1234"]})
        for fn in ("vault.db", "linker.db"):
            with open(os.path.join(d, fn), "rb") as f:
                data = f.read()
            for name in (b"phone_head", b"phone_tail", b"account_no", b"phone", b"account"):
                self.assertNotIn(name, data)
        n.close()
        shutil.rmtree(d)

    def test_reopen_keeps_everything(self):
        self.n.close()
        self.n = Natto(self.dir)
        self.assertEqual(self.pull("通知"), ITEMS)


class TestPlacement(unittest.TestCase):
    """置き場を別々の場所に置き分けられること(奪われてはいけないのは対応表の側)。"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def paths(self):
        return {"vault_path": os.path.join(self.dir, "a", "vault.db"),
                "linker_path": os.path.join(self.dir, "b", "linker.db"),
                "lexicon_path": os.path.join(self.dir, "c", "lexicon.json")}

    def test_places_go_where_they_are_told(self):
        p = self.paths()
        n = Natto(**p)
        n.put("p1", ITEMS, TEMPLATE, T0)
        n.close()
        for v in p.values():
            self.assertTrue(os.path.exists(v), v)
        # 置き分けた先から、そのまま開き直せる
        again = Natto(**p)
        got = {k: v[0] for k, v in again.pull("p1", "通知", T0).items()}
        self.assertEqual(got, ITEMS)
        again.close()

    def test_paths_are_reported(self):
        n = Natto(self.dir)
        self.assertEqual(n.paths["vault"], os.path.join(self.dir, "vault.db"))
        self.assertEqual(set(n.paths), {"vault", "linker", "lexicon"})  # blobsは使う時だけ
        n.close()

    def test_root_and_overrides_can_be_mixed(self):
        far = os.path.join(self.dir, "elsewhere", "linker.db")
        n = Natto(os.path.join(self.dir, "root"), linker_path=far)
        n.put("p1", ITEMS, TEMPLATE, T0)
        n.close()
        self.assertTrue(os.path.exists(far))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "root", "vault.db")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "root", "linker.db")))

    def test_incomplete_placement_raises(self):
        with self.assertRaises(ValueError):
            Natto(vault_path=os.path.join(self.dir, "vault.db"))  # rootも他も無い

    def test_blobs_need_a_place_too(self):
        with self.assertRaises(ValueError):
            Natto(blob_kinds=("顔写真",), **self.paths())  # blobs_pathが無い
        n = Natto(blob_kinds=("顔写真",), blobs_path=os.path.join(self.dir, "d", "blobs"),
                  **self.paths())
        self.assertEqual(n.paths["blobs"], os.path.join(self.dir, "d", "blobs"))
        self.assertTrue(os.path.isdir(n.paths["blobs"]))
        n.close()


if __name__ == "__main__":
    unittest.main()

