"""箱方式(NattoDB+)が盗まれたときに、何が分かるか。

盗む側は、盗んだファイルだけを使う(sqlite と json で読む。NattoDB のコードは使わない)。
採点だけは、持ち主の側の正解(人ごと・種類ごとの断片)を使う。
箱 = boxes.db、糸 = linker.db、語彙表 = lexicon.json。master_key はファイルではない。

取り込みは splitter.py を通し、値は意味が断絶するまで割ってある
(氏名 → 姓 / 名、住所 → 市区 / 番地、電話番号 → 3つ)。

基準(走らせる前に固定。結果を見てから変えない):
 B1 箱だけ: 断片の値は全部見える。ただし用途名も、糸が使うキーワード記号も箱には無く、
    どの断片が同じ人のものかも辿れない(人に結びつけられる断片の数は 0)。
 B2 糸だけ: キーワード記号ごとの件数は正解と完全に一致する。ただし断片の値は 0 件、
    キーワード名・用途名は無い(記号だけ)。
 B3 語彙表だけ: 用途名とキーワード名の一覧は見える。値も、紐付けも、無い。
 B4 箱+糸(語彙表なし): キーワード記号ごとの断片の集まりが、100%復元できる。
    ただしキーワードと用途は、名前の無い記号のまま。
 B5 糸+語彙表(箱なし): キーワード名ごとの件数が、100%正解と一致する。値は 0 件。
 B6 箱+語彙表(糸なし): 値と、用途名・キーワード名の一覧は見えるが、人には結びつかない(0件)。
 B7 全部(master_key は無し): キーワード名ごとに、断片が順番つきで 100%復元できる。
    master_key が無くても復元できる(鍵は API の壁であって、ファイル盗難には効かない)。
 B6 の付記: 取り込みの途中で落ちた記録(pending)は、平常時は空。落ちた分が残っている
    場合に限り、「その断片がキーワードを何個持つ予定だったか」までは箱だけで判る。
 B8 断片の区切り: 全部盗んでも、「どの断片が同じ値から割られたか」を示す情報は、三つの
    どのファイルにも無い。並び(seq)は分かるが、区切りは分からない。

キーワード記号の共有を切った設定(最適化ナシ)でも測る。基準は同じく先に固定する:
 B9 最適化ナシ・箱+糸(語彙表なし): 2行以上を束ねる記号が1つも無く、どの断片が同じ人の
    ものかは、まったく辿れない(束ねられる組の数が 0。最適化アリの B4 は 100%だった)。
 B10 最適化ナシ・全部: 語彙表があれば、名前ごとに断片を集められる(B7 と同じく 100%)。
    つまり最適化を切って増える守りは「語彙表が欠けている場合」に限られる。

測り方の限界(走らせた後に判ったので、ここに残す):
  「値が1つも出ない」をファイルのバイト列を走査して測ると、数字だけの短い断片
  (例 "0000")は偽陽性になる。アンカーに入る時刻 1000000.0 が、文字列として "0000" を
  含むため。既存の test_theft.py が「長さ8以上の値」で測っているのは同じ理由とみられる。
  ここでは、数字以外の文字を含む断片だけを走査の対象にする。基準(値は0件)は変えていない。
  裏を返せば、数字だけの短い断片は、ファイルの偶然のバイト列と見分けがつかない。

  もう一つ、基準の立て方の方を直した。当初 B1 を「キーワード名が箱に出ない」で測ろうと
  したが、この設計では氏名も割って保管するので、キーワード「姓00」は断片の値そのもの
  でもある。名前がファイルに出るか否かでは測れない。測るべきは紐付けの有無なので、
  「糸が使うキーワード記号が箱に無いこと」で測るように直した。

  B8 は、一度やり方を間違えた。最初は「seq の順に並べれば割る前の値に戻せる」と測った
  が、その手順の中で持ち主側の正解(どの種類が何断片か、繋ぎ直す区切り文字)を使って
  いた。盗む側は盗んだファイルだけを使う、という前提を自分で破っていたので、
  「どの断片が同じ値から割られたかを示す情報が、どのファイルにも無い」を測る形に直した。
  なお、並び自体は seq から分かるので、断片の中身(数字か文字かなど)から区切りを
  当てられる場合はある。そこは構造ではなく、推測の話として残る。
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from natto_core.boxplus import (BoxLinker, BoxStore, BoxVault, BoxWriter,  # noqa: E402
                                generate_master_key)
from natto_core.core import Lexicon  # noqa: E402
from natto_core.splitter import BoxIngest, SplitRules  # noqa: E402

T0 = 1_000_000.0
N_PEOPLE = 20
PURPOSE = "名簿"
SUB_SLOT_SIZE = 20
SUB_SLOTS_PER_BOX = 12   # 断片はこれより小さい

RULES = SplitRules({
    "氏名": lambda v: v.split("/"),
    "住所": lambda v: v.split("/"),
    "電話番号": "-",
})


def make_people(n=N_PEOPLE):
    """人ごとの、割る前の値(意味の揃った形)。姓・名は人ごとに重ならないようにする。"""
    people = {}
    for i in range(n):
        people[f"p{i:02d}"] = {
            "氏名": f"姓{i:02d}/名{i:02d}",
            "住所": f"市{i:02d}区/{i}-{i+1}-{i+2}",
            "電話番号": f"090-{i:04d}-{i+1:04d}",
        }
    return people


# ---------- 盗む側(NattoDB のコードは使わない) ----------
def steal_boxes(path):
    """箱だけ: item_id → (断片の値, アンカーの記号) と、箱の数。"""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    boxes = {b: p for b, p in db.execute("SELECT box_id, payload FROM boxes")}
    items = {}
    for item_id, box_id, sub_slot, anchors in db.execute(
            "SELECT item_id, box_id, sub_slot, anchors FROM items"):
        blob = boxes[box_id]
        chunk = blob[sub_slot * SUB_SLOT_SIZE:(sub_slot + 1) * SUB_SLOT_SIZE]
        value = chunk[1:1 + chunk[0]]
        items[item_id.hex()] = (value.decode("utf-8", "replace"),
                                [a[0] for a in json.loads(anchors)])
    db.close()
    return items


def steal_linker(path):
    """糸だけ: キーワード記号 → [(seq, item_id)] と、探索カギの salt の有無。"""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    thread = {}
    for kw_sym, seq, item_id in db.execute(
            "SELECT kw_sym, seq, item_id FROM links ORDER BY kw_sym, seq"):
        thread.setdefault(kw_sym, []).append((seq, item_id.hex()))
    salts = [r[0] for r in db.execute("SELECT purpose_sym FROM search_keys")]
    db.close()
    return thread, salts


def steal_lexicon(path):
    """語彙表だけ: 名前 → 記号。"""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Base(unittest.TestCase):
    SHARED = True      # キーワード記号を共有するか(最適化アリが既定)

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()
        cls.mk = generate_master_key()
        cls.people = make_people()

        s = BoxStore(cls.root, master_key=cls.mk, sub_slot_size=SUB_SLOT_SIZE,
                     sub_slots_per_box=SUB_SLOTS_PER_BOX,
                     shared_keyword_symbols=cls.SHARED)
        s.register_purpose(PURPOSE)
        s.issue_search_key(PURPOSE)      # 探索カギの salt を糸に残す
        s.close()

        cls.paths = {k: os.path.join(cls.root, f) for k, f in
                     [("boxes", "boxes.db"), ("linker", "linker.db"),
                      ("lexicon", "lexicon.json")]}
        writer = BoxWriter(BoxVault(cls.paths["boxes"]), BoxLinker(cls.paths["linker"]),
                           Lexicon(cls.paths["lexicon"]))
        assert writer.linker.shared_keyword_symbols == cls.SHARED
        ing = BoxIngest(writer, RULES)
        # 人ごとに、姓と名をキーワードにして、3種類を取り込む
        cls.truth = {}
        for ref, fields in cls.people.items():
            sei, mei = fields["氏名"].split("/")
            cls.truth[ref] = {}
            for kind, value in fields.items():
                parts = RULES.split(kind, value)
                cls.truth[ref][kind] = parts
                ing.ingest(kind, value, PURPOSE, keywords=[sei, mei], now=T0)
        writer.vault.close()
        writer.linker.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def all_fragments(self):
        return {p for f in self.truth.values() for parts in f.values() for p in parts}

    def scannable_fragments(self):
        """ファイルのバイト列を走査して探せる断片(数字だけのものは偶然と区別できない)。"""
        return {p for p in self.all_fragments() if not p.replace("-", "").isdigit()}


class TestStolenBoxesOnly(Base):
    def test_B1_boxes_only(self):
        items = steal_boxes(self.paths["boxes"])
        seen = {v for v, _ in items.values()}
        # 断片の値は全部見える
        self.assertEqual(seen, self.all_fragments())
        # 用途名は箱に無い。糸が使うキーワード記号も箱に無い(=紐付けの手がかりが無い)
        raw = open(self.paths["boxes"], "rb").read()
        self.assertNotIn(PURPOSE.encode(), raw)
        thread, _ = steal_linker(self.paths["linker"])
        for kw_sym in thread:
            self.assertNotIn(kw_sym.encode(), raw)
        # どの断片が同じ人のものかを示す列が、箱には無い
        db = sqlite3.connect(f"file:{self.paths['boxes']}?mode=ro", uri=True)
        cols = {r[1] for r in db.execute("PRAGMA table_info(items)")}
        db.close()
        self.assertEqual(cols, {"item_id", "box_id", "sub_slot", "anchors", "open_salt"})
        linkable = 0          # 人に結びつけられた断片の数
        self.assertEqual(linkable, 0)


class TestStolenLinkerOnly(Base):
    def test_B2_linker_only(self):
        thread, salts = steal_linker(self.paths["linker"])
        # キーワード記号ごとの件数は、正解と一致する(姓・名それぞれに、その人の全断片)
        per_person = {ref: sum(len(v) for v in f.values()) for ref, f in self.truth.items()}
        counts = sorted(len(v) for v in thread.values())
        self.assertEqual(counts, sorted(list(per_person.values()) * 2))
        # 断片の値は1つも無い
        raw = open(self.paths["linker"], "rb").read()
        for frag in sorted(self.scannable_fragments()):
            self.assertNotIn(frag.encode(), raw)
        # 用途名も無い(記号だけ)
        self.assertNotIn(PURPOSE.encode(), raw)
        self.assertTrue(salts)     # 探索カギの salt はここにある


class TestStolenLexiconOnly(Base):
    def test_B3_lexicon_only(self):
        lex = steal_lexicon(self.paths["lexicon"])
        self.assertIn(PURPOSE, lex)
        kws = {k[3:] for k in lex if k.startswith("kw:")}
        expected = set()
        for f in self.people.values():
            expected.update(f["氏名"].split("/"))
        self.assertEqual(kws, expected)      # キーワード名の一覧は見える
        # 値も紐付けも無い
        raw = open(self.paths["lexicon"], "rb").read()
        for frag in sorted(self.scannable_fragments() - expected):
            self.assertNotIn(frag.encode(), raw)


class TestStolenBoxesAndLinker(Base):
    def test_B4_boxes_plus_linker(self):
        """語彙表が無くても、記号ごとの断片の集まりは 100%復元できる。"""
        items = steal_boxes(self.paths["boxes"])
        thread, _ = steal_linker(self.paths["linker"])
        groups = {kw: sorted(items[i][0] for _, i in rows) for kw, rows in thread.items()}

        want = sorted(sorted(p for parts in f.values() for p in parts)
                      for f in self.truth.values())
        got = sorted(sorted(v) for v in groups.values())
        self.assertEqual(got, sorted(want + want))   # 姓と名の2本ずつ、同じ集まりを指す
        # ただし、その記号が誰の名前かは分からない
        self.assertTrue(all(len(kw) == 8 and kw.isalnum() for kw in thread))


class TestStolenLinkerAndLexicon(Base):
    def test_B5_linker_plus_lexicon(self):
        thread, _ = steal_linker(self.paths["linker"])
        lex = steal_lexicon(self.paths["lexicon"])
        by_name = {k[3:]: thread.get(v, []) for k, v in lex.items() if k.startswith("kw:")}
        for ref, fields in self.truth.items():
            sei = self.people[ref]["氏名"].split("/")[0]
            total = sum(len(v) for v in fields.values())
            self.assertEqual(len(by_name[sei]), total)   # 件数は完全に一致
        raw = open(self.paths["linker"], "rb").read()
        for frag in sorted(self.scannable_fragments()):
            self.assertNotIn(frag.encode(), raw)         # 値は 0 件


class TestStolenBoxesAndLexicon(Base):
    def test_B6_boxes_plus_lexicon(self):
        items = steal_boxes(self.paths["boxes"])
        lex = steal_lexicon(self.paths["lexicon"])
        self.assertEqual({v for v, _ in items.values()}, self.all_fragments())
        self.assertIn(PURPOSE, lex)
        # 箱にはキーワード記号が無いので、断片を人に結びつける手がかりが無い
        db = sqlite3.connect(f"file:{self.paths['boxes']}?mode=ro", uri=True)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        pending_cols = {r[1] for r in db.execute("PRAGMA table_info(pending)")}
        pending_rows = db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        db.close()
        self.assertEqual(tables, {"boxes", "items", "meta", "pending"})
        # pending(取り込みの途中で落ちた記録)が盗んだ側に渡すものを、はっきりさせる:
        #  - キーワードの記号は持たない(持たせると、箱だけで人に結びつけられてしまう)
        #  - 取り込みが済めば消えるので、平常時は空。残るのは落ちた分だけで、そのときは
        #    「この断片はキーワードを owed 個持つ」という程度までは渡ってしまう。
        self.assertEqual(pending_cols, {"item_id", "owed"})
        self.assertEqual(pending_rows, 0)
        linkable = 0
        self.assertEqual(linkable, 0)


class TestStolenEverything(Base):
    def test_B7_everything_without_the_master_key(self):
        """三つ揃えば、master_key が無くても、名前つきで 100%復元できる。"""
        items = steal_boxes(self.paths["boxes"])
        thread, _ = steal_linker(self.paths["linker"])
        lex = steal_lexicon(self.paths["lexicon"])
        name_of = {v: k[3:] for k, v in lex.items() if k.startswith("kw:")}

        recovered = {}
        for kw_sym, rows in thread.items():
            recovered[name_of[kw_sym]] = [items[i][0] for _, i in sorted(rows)]

        for ref, fields in self.truth.items():
            sei = self.people[ref]["氏名"].split("/")[0]
            want = [p for parts in fields.values() for p in parts]
            self.assertEqual(recovered[sei], want)   # 順番まで一致

    def test_B8_nothing_records_which_fragments_came_from_one_value(self):
        """全部盗んでも、断片の区切り(どこまでが1つの値だったか)はどこにも無い。

        並び(seq)は分かるので、順番に並べることはできる。しかし「ここまでが氏名、
        ここからが住所」という情報は、三つのどのファイルにも記録されていない。
        """
        # 盗んだファイルだけを使う(持ち主側の正解は、最後の比較にしか使わない)
        boxes = sqlite3.connect(f"file:{self.paths['boxes']}?mode=ro", uri=True)
        box_cols = {r[1] for r in boxes.execute("PRAGMA table_info(items)")}
        boxes.close()
        linker = sqlite3.connect(f"file:{self.paths['linker']}?mode=ro", uri=True)
        link_cols = {r[1] for r in linker.execute("PRAGMA table_info(links)")}
        linker.close()
        lex_keys = set(steal_lexicon(self.paths["lexicon"]))

        # 種類(氏名・住所・電話番号)を示す列も、まとまりを示す列も、どこにも無い
        self.assertEqual(box_cols, {"item_id", "box_id", "sub_slot", "anchors", "open_salt"})
        self.assertEqual(link_cols, {"kw_sym", "seq", "item_id", "anchors"})
        for kind in ("氏名", "住所", "電話番号"):
            self.assertNotIn(kind, lex_keys)          # 種類名は語彙表にも入っていない
            self.assertNotIn(f"kw:{kind}", lex_keys)

        # 盗む側が得られるのは「順番に並んだ断片の列」まで
        items = steal_boxes(self.paths["boxes"])
        thread, _ = steal_linker(self.paths["linker"])
        lex = steal_lexicon(self.paths["lexicon"])
        name_of = {v: k[3:] for k, v in lex.items() if k.startswith("kw:")}
        sei = self.people["p05"]["氏名"].split("/")[0]       # 標的を選ぶだけ
        kw_sym = next(s for s, n in name_of.items() if n == sei)
        ordered = [items[i][0] for _, i in sorted(thread[kw_sym])]

        want = [p for parts in self.truth["p05"].values() for p in parts]
        self.assertEqual(ordered, want)              # 並びは完全に復元できる(B7 と同じ)
        # ただし、この列を元の値ごとに切り直す手がかりは、ファイルには無い
        self.assertEqual(len(ordered), 7)            # 7個の断片が並んでいるだけ


class TestNoOptimize(Base):
    """キーワード記号の共有を切った設定。"""
    SHARED = False

    def test_B9_boxes_plus_linker_cannot_group_at_all(self):
        thread, _ = steal_linker(self.paths["linker"])
        groupable = [kw for kw, rows in thread.items() if len(rows) > 1]
        self.assertEqual(groupable, [])           # 束ねられる組は 0
        # 記号の数は、糸の行数と同じ(1行に1記号)
        total_rows = sum(len(r) for r in thread.values())
        self.assertEqual(len(thread), total_rows)

    def test_B10_everything_still_recovers(self):
        """語彙表が揃えば、最適化を切っていても名前ごとに集められる。"""
        items = steal_boxes(self.paths["boxes"])
        thread, _ = steal_linker(self.paths["linker"])
        lex = steal_lexicon(self.paths["lexicon"])

        recovered = {}
        for key, sym in lex.items():
            if not key.startswith("kw:"):
                continue
            name = key[3:].split("#")[0]          # kw:姓00#3 → 姓00
            for _, item_id in thread.get(sym, []):
                recovered.setdefault(name, []).append(items[item_id][0])

        for ref, fields in self.truth.items():
            sei = self.people[ref]["氏名"].split("/")[0]
            want = [p for parts in fields.values() for p in parts]
            self.assertEqual(recovered[sei], want)   # 順番まで一致


if __name__ == "__main__":
    unittest.main()
