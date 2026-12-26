"""マップ(datamap.py)の、構造の性質の確認。攻撃に対する評価ではない。

基準(走らせる前に固定。結果を見てから変えない。変えたときは、その旨をここへ書く):
 M1  組み立て: 作ったマップを使うと、1人分が、まとまり(氏名・住所)と、まとまりの無いもの(メモ)に分かれて、
     元の値が全部戻る。まとまりの順は groups に並べた順、まとまりの中の種類の順も並べた順。
 M2  複数: 住所が2つある人は groups["住所"] が2件で、値の組が元のとおり。同じ種類に複数の値(山田・山口)があると、順番が保たれる。
 M3  値が入らない: マップの置き場のファイル全体に、値・用途名・種類名・まとまりの名前が、1つも出ない。
     (誰のものか(ref)は出る。それは持つ。)
 M4  使う側は対応表を持たない: 対応表のファイルを消しても、MapReader は同じ結果を返す。
     MapReader の引数に、核(Natto)も対応表(Linker)も無い。
 M5  マップだけ盗まれても値は無い: 保管庫が空だと、use は全件 missing で、値は1つも返らない。
 M6  古い記録: 作った後に、本体で消したアイテムは missing に数え、新しく足したアイテムはマップに出ない。他は変わらず返る。
     新しく作ったマップには、足した分が出て、消した分は出ない。
 M7  断片も載る: 撤回(erase=False)で、どの用途にも付かなくなったアイテムは、用途の糸(pull)では、どの用途でも返らない。
     そのあとに作ったマップには載り、使うと値が返る。
 M8  作る側の約束: アイテムが無い人は KeyError。1つの種類を2つのまとまりに入れると ValueError。
 M9  出口の速さ: アイテムn個の人のマップを使うと、ready_at は start + per_item_sec × n。続けて使うと、さらに同じだけ進む。
 M10 1日の上限: daily_cap=2 のとき、同じ日の3つ目のマップを使うと、拒否はされず結果が返り、ready_at は翌日の0時以降。
 M11 知らないID: KeyError。1件として数え(時計が per_item_sec だけ進む)、記録に ok=False で残る。
 M12 記録: 作る側と使う側の記録(別ファイル)は、連鎖が壊れていない。値・ref・用途名・種類名・まとまりの名前が出ない。summarize が動く。
 M13 大きなデータ: blob の種類を持つ人のマップは、bytes を返し、重さに応じた待ち(bytes_per_sec)が足される。
 M14 処分: dispose すると、使えず(KeyError)、ids から消え、置き場のファイルに map_id が残らない。
 M15 時計つきの核: 時計をつないだ核では、時刻を渡さずに作れる。作った時刻は、時計の値。時刻を渡すと ValueError。
 M16 2回作る: 同じ人のマップを2回作ると、別の map_id になり、どちらも使える。ids は作った順。
 M17 検出力: M3 の検査は、値をマップの置き場へ入れた版を、見つけられる。M4 の検査は、対応表が必要な版を、見つけられる。
 M18 盗まれたとき(限界の確認。M1〜M17 が通ったあとに、README の盗難の節にならって追加した基準):
     マップの置き場と保管庫だけ(語彙表も対応表も無い)でも、人ごと・まとまりごとの値が、全部復元できる(名前の無い記号で)。
     マップの置き場だけでは、値は1つも復元できない(M5 と同じ)。

効率化(基準は、実装の前に固定):
 E1 往復: どんな並び(順番が255超、まとまり無し、16進でない記号やトークン、日本語、空)でも、add したものが get でそのまま返る。
 E2 大きさ: モデルE・100人のマップの置き場が、効率化前(450,560バイト)の1/3以下(150,000バイト以下)。
 E3 既存: 既存の184件は、M17 の「値を混ぜた偽物」の作り方(置き場の表の形が変わったため)以外は変えずに通る。
 E4 値の漏れ: M3 の検査は、新しい形式でも通る(M3 と M17 がそのまま見る)。
"""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from natto_core import Natto, Template, MapStore, MapIssuer, MapReader
from natto_core import audit
from natto_core.core import Vault, Lexicon

ITEMS = {
    "family_name": "山田", "given_name": "太郎",
    "country": "日本", "region": "関東", "prefecture": "東京都", "city": "港区",
    "street": "1-2-3", "building": "メゾン101",
    "memo_text": "備考テキスト",
}
GROUPS = {
    "氏名": ["family_name", "given_name"],
    "住所": ["country", "region", "prefecture", "city", "street", "building"],
}
ADDR_KINDS = GROUPS["住所"]
TEMPLATE = Template({
    "family_name": ["通知", "名簿", "年賀状"],
    "given_name": ["通知", "名簿", "年賀状"],
    **{k: ["通知", "年賀状"] for k in ADDR_KINDS},
    "memo_text": ["専用"],
    "phone": ["連絡"],
    "photo": ["本人確認"],
})
NEEDLES = ["山田", "太郎", "日本", "関東", "東京都", "港区", "1-2-3", "メゾン101", "備考テキスト",
           "通知", "名簿", "年賀状", "専用", "氏名", "住所",
           "family_name", "given_name", "country", "region", "prefecture", "city", "street",
           "building", "memo_text"]
T0 = 1_000_000.0
REF = "ref-test-0001"
N_ITEMS = len(ITEMS)  # 9


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def leaks(path, needles=NEEDLES):
    data = read_bytes(path)
    return [s for s in needles if s.encode() in data]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()                      # 保管庫・対応表・語彙表
        self.mdir = tempfile.mkdtemp()                     # マップの置き場と、2つの記録(別の場所)
        self.n = Natto(self.dir)
        self.n.put(REF, ITEMS, TEMPLATE, T0)
        self.store = MapStore(os.path.join(self.mdir, "maps.db"))
        self.issuer_log = os.path.join(self.mdir, "issuer.jsonl")
        self.reader_log = os.path.join(self.mdir, "reader.jsonl")
        self.issuer = MapIssuer(self.n, self.store, GROUPS, audit_path=self.issuer_log)
        self.reader = self.new_reader()

    def new_reader(self, **kw):
        return MapReader(self.n.vault, self.store, self.n.lex, audit_path=self.reader_log, **kw)

    def tearDown(self):
        self.store.close()
        self.n.close()
        shutil.rmtree(self.dir)
        shutil.rmtree(self.mdir)

    def make(self, ref=REF):
        return self.issuer.make(ref, who="system", now=T0)


class TestAssemble(Base):
    def test_M1_assembles_one_person(self):
        res = self.reader.use(self.make(), who="mgr")
        self.assertEqual(list(res.groups), ["氏名", "住所"])
        self.assertEqual(res.groups["氏名"], [{"family_name": "山田", "given_name": "太郎"}])
        self.assertEqual(res.groups["住所"], [{k: ITEMS[k] for k in ADDR_KINDS}])
        self.assertEqual(list(res.groups["住所"][0]), ADDR_KINDS)
        self.assertEqual(res.singles, {"memo_text": ["備考テキスト"]})
        self.assertEqual(res.missing, 0)
        self.assertEqual(res.n, N_ITEMS)
        self.assertEqual((res.ref, res.made_at), (REF, T0))

    def test_M2_two_addresses_and_order(self):
        self.n.put("ref-2", {"country": ["日本", "日本"], "prefecture": ["東京都", "大阪府"],
                             "family_name": ["山田", "山口"]}, TEMPLATE, T0)
        res = self.reader.use(self.make("ref-2"))
        self.assertEqual(res.groups["住所"], [{"country": "日本", "prefecture": "東京都"},
                                            {"country": "日本", "prefecture": "大阪府"}])
        self.assertEqual(res.groups["氏名"], [{"family_name": "山田"}, {"family_name": "山口"}])


class TestSeparation(Base):
    def test_M3_map_store_holds_no_values_or_names(self):
        self.make()
        self.store.db.commit()
        self.assertEqual(leaks(os.path.join(self.mdir, "maps.db")), [])
        self.assertIn(REF.encode(), read_bytes(os.path.join(self.mdir, "maps.db")))  # 誰のものかは持つ

    def test_M4_reader_needs_no_linker(self):
        mid = self.make()
        expect = self.reader.use(mid)
        self.n.close()
        os.remove(os.path.join(self.dir, "linker.db"))
        vault = Vault(os.path.join(self.dir, "vault.db"))
        r = MapReader(vault, self.store, Lexicon(os.path.join(self.dir, "lexicon.json")))
        got = r.use(mid)
        self.assertEqual((got.groups, got.singles), (expect.groups, expect.singles))
        vault.close()
        self.n = Natto(self.dir)  # tearDown のため
        params = MapReader.__init__.__code__.co_varnames[:MapReader.__init__.__code__.co_argcount]
        for bad in ("natto", "n", "linker"):
            self.assertNotIn(bad, params)

    def test_M5_map_alone_gives_no_values(self):
        mid = self.make()
        empty = Vault(os.path.join(self.mdir, "empty_vault.db"))
        res = MapReader(empty, self.store, self.n.lex).use(mid)
        self.assertEqual((res.groups, res.singles, res.missing), ({}, {}, N_ITEMS))
        empty.close()

    def test_M8_issuer_promises(self):
        with self.assertRaises(KeyError):
            self.issuer.make("nobody", now=T0)
        with self.assertRaises(ValueError):
            MapIssuer(self.n, self.store, {"a": ["country"], "b": ["country"]})


class TestOldRecord(Base):
    def test_M6_map_is_old_record(self):
        mid = self.make()
        self.n.revoke(REF, "専用", erase=True)                     # メモを本体から消す
        self.n.put(REF, {"phone": "090-0000"}, TEMPLATE, T0)       # 足す
        old = self.reader.use(mid)
        self.assertEqual(old.missing, 1)
        self.assertNotIn("memo_text", old.singles)
        self.assertNotIn("phone", old.singles)
        self.assertEqual(old.groups["氏名"], [{"family_name": "山田", "given_name": "太郎"}])
        self.assertEqual(len(old.groups["住所"][0]), len(ADDR_KINDS))
        new = self.reader.use(self.make())
        self.assertEqual(new.singles, {"phone": ["090-0000"]})
        self.assertEqual(new.missing, 0)

    def test_M7_fragments_are_in_the_map(self):
        self.n.revoke(REF, "専用", erase=False)
        for purpose in ("通知", "名簿", "年賀状", "専用", "連絡"):
            self.assertNotIn("memo_text", self.n.pull(REF, purpose, T0))
        res = self.reader.use(self.make())
        self.assertEqual(res.singles, {"memo_text": ["備考テキスト"]})

    def test_M16_two_maps_of_one_person(self):
        a = self.issuer.make(REF, now=T0)
        b = self.issuer.make(REF, now=T0 + 10)
        self.assertNotEqual(a, b)
        self.assertEqual([i for i, _ in self.store.ids(REF)], [a, b])
        for m in (a, b):
            self.assertEqual(self.reader.use(m).missing, 0)

    def test_M14_dispose(self):
        mid = self.make()
        keep = self.make()
        self.assertTrue(self.store.dispose(mid))
        self.assertFalse(self.store.dispose(mid))
        with self.assertRaises(KeyError):
            self.reader.use(mid)
        self.assertEqual([i for i, _ in self.store.ids()], [keep])
        self.store.db.commit()
        self.assertNotIn(mid.encode(), read_bytes(os.path.join(self.mdir, "maps.db")))


class TestExit(Base):
    def test_M9_charge_by_items(self):
        r = self.new_reader(per_item_sec=0.2)
        mid = self.make()
        a = r.use(mid).ready_at
        b = r.use(mid).ready_at
        self.assertAlmostEqual(a, 0.2 * N_ITEMS, places=9)
        self.assertAlmostEqual(b, 0.4 * N_ITEMS, places=9)

    def test_M10_daily_cap_waits(self):
        r = self.new_reader(per_item_sec=0.2, daily_cap=2)
        mid = self.make()
        r.use(mid)
        r.use(mid)
        third = r.use(mid)
        self.assertEqual(third.missing, 0)           # 拒否はされない
        self.assertGreaterEqual(third.ready_at, 86400.0)

    def test_M11_unknown_map_is_counted_and_logged(self):
        r = self.new_reader(per_item_sec=0.2)
        with self.assertRaises(KeyError):
            r.use("mp-0000000000000000", who="mgr")
        self.assertAlmostEqual(r.exit.clock, 0.2, places=9)
        last = json.loads(read_bytes(self.reader_log).decode().splitlines()[-1])
        self.assertFalse(last["ok"])
        self.assertEqual(last["n"], 0)


class TestAudit(Base):
    def test_M12_logs(self):
        mid = self.make()
        self.reader.use(mid, who="mgr")
        with self.assertRaises(KeyError):
            self.reader.use("mp-ffffffffffffffff", who="mgr")
        for path in (self.issuer_log, self.reader_log):
            self.assertTrue(audit.verify_audit(path))
            text = read_bytes(path).decode()
            for s in NEEDLES + [REF]:
                self.assertNotIn(s, text)
        calls, items = audit.summarize(self.reader_log)
        self.assertEqual(sum(calls.values()), 2)
        self.assertEqual(sum(items.values()), N_ITEMS)
        self.assertEqual(sum(audit.summarize(self.issuer_log)[1].values()), N_ITEMS)


class TestBlob(unittest.TestCase):
    def test_M13_blob(self):
        d, m = tempfile.mkdtemp(), tempfile.mkdtemp()
        n = Natto(d, blob_kinds=("photo",))
        n.put(REF, {"family_name": "山田", "photo": b"x" * 5000}, TEMPLATE, T0)
        store = MapStore(os.path.join(m, "maps.db"))
        mid = MapIssuer(n, store, GROUPS).make(REF, now=T0)
        r = MapReader(n.vault, store, n.lex, blobs=n.blobs, blob_kinds=("photo",),
                      per_item_sec=0.2, bytes_per_sec=1000)
        res = r.use(mid)
        self.assertEqual(res.singles["photo"], [b"x" * 5000])
        self.assertAlmostEqual(res.ready_at, 0.2 * 2 + 5.0, places=9)
        store.close()
        n.close()
        shutil.rmtree(d)
        shutil.rmtree(m)


class FixedClock:
    def __init__(self, t):
        self.t = t

    def read(self):
        return self.t


class TestClockWire(unittest.TestCase):
    def test_M15_clock(self):
        d, m = tempfile.mkdtemp(), tempfile.mkdtemp()
        n = Natto(d, clock=FixedClock(T0 + 5))
        n.put(REF, {"family_name": "山田"}, TEMPLATE)
        store = MapStore(os.path.join(m, "maps.db"))
        issuer = MapIssuer(n, store, GROUPS)
        mid = issuer.make(REF)
        self.assertEqual(store.get(mid)[1], T0 + 5)
        with self.assertRaises(ValueError):
            issuer.make(REF, now=T0)
        store.close()
        n.close()
        shutil.rmtree(d)
        shutil.rmtree(m)


class TestTheft(Base):
    def test_M18_map_and_vault_together_restore_everything(self):
        self.n.put("ref-2", {"family_name": "佐藤", "country": "日本", "prefecture": "大阪府"}, TEMPLATE, T0)
        ids = [self.make(), self.make("ref-2")]
        self.store.db.commit()
        got = {}  # 語彙表も対応表も使わない。置き場と保管庫だけ。
        for mid in ids:
            ref, _made, rows = self.store.get(mid)
            for ksym, _seq, token, gsym, inst in rows:
                got.setdefault(ref, {}).setdefault((gsym, inst), {})[ksym] = self.n.vault.get(token)[0]
        self.assertEqual(sorted(got), sorted([REF, "ref-2"]))
        vals = {ref: sorted(v for g in grp.values() for v in g.values()) for ref, grp in got.items()}
        self.assertEqual(vals[REF], sorted(ITEMS.values()))
        self.assertEqual(vals["ref-2"], sorted(["佐藤", "日本", "大阪府"]))
        # マップだけでは、値は取れない(保管庫が無ければ、トークンだけ)
        for mid in ids:
            _ref, _made, rows = self.store.get(mid)
            for row in rows:
                self.assertTrue(all(isinstance(x, (str, int, type(None))) for x in row))
                self.assertNotIn(row[2], ITEMS.values())


class TestDetection(Base):
    def test_M17_checks_have_teeth(self):
        self.make()
        path = os.path.join(self.mdir, "maps.db")
        self.store.db.commit()
        self.assertEqual(leaks(path), [])
        # 値を置き場へ入れた版(偽物): M3 の検査は見つける
        self.store.db.execute("UPDATE maps SET body = body || ?", ("山田".encode(),))
        self.store.db.commit()
        self.assertIn("山田", leaks(path))
        # 対応表が要る版(偽物): 対応表を消すと動かない。本物は M4 で動く
        self.n.close()
        os.remove(os.path.join(self.dir, "linker.db"))
        self.n = Natto(self.dir)  # 空の対応表ができる
        with self.assertRaises(KeyError):
            MapIssuer(self.n, self.store, GROUPS).make(REF, now=T0)


class TestPacking(unittest.TestCase):
    def test_E1_round_trip(self):
        from natto_core.datamap import pack_entries, unpack_entries
        h8, h16 = "0a1b2c3d", "0123456789abcdef"
        cases = [
            [],
            [(h8, 0, h16, None, None)],
            [(h8, 0, h16, h8, 0), (h8, 300, h16, "ffffffff", 70000), ("00000000", 1, "f" * 16, None, 5)],
            [(h8, 0, "山田-token", "住所", 1), (h8, 2, h16, None, None)],       # 16進でない → 文字列のまま
            [("種類", 0, h16, h8, 0)],
            [(h8, 128, h16, h8, 127), (h8, 16384, h16, h8, 16383)],           # 区切りの値
        ]
        for rows in cases:
            self.assertEqual(unpack_entries(pack_entries(rows)), rows)
        import random
        rnd = random.Random(7)
        for _ in range(200):
            rows = [(rnd.randbytes(4).hex(), rnd.randint(0, 5), rnd.randbytes(8).hex(),
                     rnd.choice([None, "11882600", "98e287df"]), rnd.choice([None, 0, 1, 200])) for _ in range(rnd.randint(0, 80))]
            self.assertEqual(unpack_entries(pack_entries(rows)), rows)

    def test_E2_size_100_people(self):
        sys_path = os.path.dirname(__file__)
        import sys
        sys.path.insert(0, sys_path)
        from test_blob import make_people_e
        from natto_core.models import NEED_E, BLOB_KINDS_E, template_from_need, NAME, ADDR, TEL, BIRTH, BANK
        from natto_core.persona import Persona
        root, md = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        self.addCleanup(shutil.rmtree, md)
        n = Natto(root, blob_kinds=BLOB_KINDS_E)
        self.addCleanup(n.close)
        p = Persona(n, template_from_need(NEED_E))
        handles = [p.register(b, T0) for b in make_people_e().values()]
        store = MapStore(os.path.join(md, "maps.db"))
        iss = MapIssuer(n, store, {"氏名": NAME, "住所": ADDR, "電話": TEL, "誕生日": BIRTH, "口座": BANK})
        for h in handles:
            iss.make(h, who="system", now=T0)
        store.close()
        self.assertLessEqual(os.path.getsize(os.path.join(md, "maps.db")), 150_000)


if __name__ == "__main__":
    unittest.main()
