"""NattoDB+(箱方式・分離やり直し版)のテスト。

B系: 基本の出し入れ   S系: 三つの置き場の分離(糸が単体で辿れないこと)
A系: アンカーと時間防御   K系: 鍵(保険)   X系: 箱の仕組み(区画・shuffle・compact)
"""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from natto_core.boxplus import (BoxConsent, BoxEraser, BoxKeyIssuer, BoxMaintenance,
                               BoxPurposes, BoxReader, BoxStore, BoxVault, BoxWriter,
                               generate_master_key, measure_fragments, size_for)
from natto_core.boxplus import BoxGrant, BoxKeys, BoxLinker
from natto_core.core import Lexicon, WAIT

T0 = 1_000_000.0

# 区画の大きさに既定値は無いので、テストは自分で決める(このテスト用の値であって、
# 推奨値ではない。実際に使うときは measure_fragments() / size_for() で測って決める)。
SUB_SLOT_SIZE = 20
SUB_SLOTS_PER_BOX = 12


def new_store(root, master_key, **kw):
    """新しく作るときの寸法を補う(開き直すときは、ファイルが覚えているので要らない)。"""
    kw.setdefault("sub_slot_size", SUB_SLOT_SIZE)
    kw.setdefault("sub_slots_per_box", SUB_SLOTS_PER_BOX)
    return BoxStore(root, master_key=master_key, **kw)


def item_of(open_key):
    """開封カギからitem_id(hex)を取り出す(narrow/widenに渡すため)。"""
    return open_key.split(":")[2]


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.mk = generate_master_key()
        self.store = new_store(self.root, self.mk)
        self.store.register_purpose("P1")
        self.store.register_purpose("P2")

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def raw(self, name):
        return open(os.path.join(self.root, name), "rb").read()


class TestBasics(Base):
    def test_B1_put_search_open(self):
        self.store.put(b"minato", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.assertEqual(len(self.store.search("tanaka", sk, now=T0)), 1)

    def test_B2_put_returns_open_key_that_opens(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        self.assertEqual(self.store.open(key, now=T0), b"abc")

    def test_B3_unregistered_purpose_raises(self):
        with self.assertRaises(ValueError):
            self.store.put(b"abc", "unknown", [], now=T0)

    def test_B4_search_key_of_another_purpose_finds_nothing(self):
        self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk2 = self.store.issue_search_key("P2")
        self.assertEqual(self.store.search("tanaka", sk2, now=T0), [])

    def test_B5_unknown_keyword_finds_nothing(self):
        self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.assertEqual(self.store.search("suzuki", sk, now=T0), [])

    def test_B6_update_changes_value_and_returns_new_key(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        new_key = self.store.update(key, b"xyz", now=T0)
        self.assertIsNotNone(new_key)
        self.assertEqual(self.store.open(new_key, now=T0), b"xyz")

    def test_B7_delete_removes_fragment_and_thread(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.assertTrue(self.store.delete(key))
        self.assertIsNone(self.store.open(key, now=T0))
        self.assertEqual(self.store.search("tanaka", sk, now=T0), [])

    def test_B8_now_is_required(self):
        key = self.store.put(b"a", "P1", [], now=T0)
        sk = self.store.issue_search_key("P1")
        for call in (lambda: self.store.put(b"a", "P1", [], now=None),
                     lambda: self.store.search("k", sk, now=None),
                     lambda: self.store.open(key, now=None)):
            with self.assertRaises(ValueError):
                call()

    def test_B9_reopen_from_disk_keeps_everything(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.store.close()
        again = BoxStore(self.root, master_key=self.mk)
        self.assertEqual(again.search("tanaka", sk, now=T0), [item_of(key)])
        self.assertEqual(again.open(key, now=T0), b"abc")
        again.close()
        self.store = BoxStore(self.root, master_key=self.mk)  # tearDown 用に開き直す

    def test_B10_rename_purpose_keeps_keys_and_anchors_working(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.store.rename_purpose("P1", "P1new")
        self.assertEqual(self.store.open(key, now=T0), b"abc")
        self.assertEqual(self.store.search("tanaka", sk, now=T0), [item_of(key)])

    def test_B11_rename_unknown_purpose_raises(self):
        with self.assertRaises(ValueError):
            self.store.rename_purpose("unknown", "whatever")


class TestSeparation(Base):
    """三つの置き場に分かれていること。奪われてはいけないのは糸。

    生のバイト列を走査する検査では、**短い名前を使わない**。区画の余白はランダムな
    バイトで埋めてあり(断片の長さを隠すための防御)、2文字の名前は偶然そこに現れる。
    実測: 300回のうち boxes.db に "P1" が3回(1.0%)、"P2" が1回。6文字の "tanaka" と
    4文字の "taro" は0回。基準の意図は変えず、偶然で落ちない長さの名前で確かめる。
    """

    SCAN_PURPOSE = "scan-purpose-label"      # 走査用。偶然では現れない長さ

    def setUp(self):
        super().setUp()
        self.store.register_purpose(self.SCAN_PURPOSE)
        for frag in ["minato", "1-2-3", "090", "1111", "2222"]:
            self.store.put(frag.encode(), self.SCAN_PURPOSE, ["tanaka", "taro"], now=T0)
        self.store.vault.commit()
        self.store.linker.commit()

    def test_S1_three_files_exist(self):
        self.assertEqual(sorted(os.listdir(self.root)),
                         ["boxes.db", "lexicon.json", "linker.db"])

    def scan_names(self):
        return ["tanaka", "taro", self.SCAN_PURPOSE]

    def test_S2_box_file_has_no_keyword_or_purpose_names(self):
        raw = self.raw("boxes.db")
        for name in self.scan_names():
            self.assertNotIn(name.encode(), raw)

    def test_S3_box_file_holds_only_boxes_and_items(self):
        db = sqlite3.connect(os.path.join(self.root, "boxes.db"))
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cols = {r[1] for r in db.execute("PRAGMA table_info(pending)")}
        db.close()
        self.assertEqual(tables, {"boxes", "items", "meta", "pending"})
        # pending は「糸を何行書く予定か」だけ。キーワードの記号は持たない
        # ——記号を箱に置くと、箱だけを盗んだ側に糸を渡すことになるため。
        self.assertEqual(cols, {"item_id", "owed"})

    def test_S3b_pending_is_empty_once_the_put_finished(self):
        """平常時は空。残っているのは落ちた分だけ。"""
        self.store.put(b"minato", "P1", ["tanaka"], now=T0)
        self.assertEqual(self.store.vault.pending_rows(), [])

    def test_S4_linker_file_holds_no_fragments(self):
        raw = self.raw("linker.db")
        for frag in ["minato", "1-2-3", "090", "1111", "2222"]:
            self.assertNotIn(frag.encode(), raw)

    def test_S5_linker_file_holds_no_names(self):
        raw = self.raw("linker.db")
        for name in self.scan_names():
            self.assertNotIn(name.encode(), raw)

    def test_S6_box_file_alone_cannot_follow_the_thread(self):
        db = sqlite3.connect(os.path.join(self.root, "boxes.db"))
        cols = {r[1] for r in db.execute("PRAGMA table_info(items)")}
        db.close()
        self.assertEqual(cols, {"item_id", "box_id", "sub_slot", "anchors", "open_salt"})

    def test_S7_lexicon_holds_names_but_no_fragments(self):
        """語彙表には用途名とキーワードが平文で入る(書き込み側に秘密を持たせない代償)。
        ただし断片そのものは入らない。"""
        with open(os.path.join(self.root, "lexicon.json"), encoding="utf-8") as f:
            lex = json.load(f)
        self.assertEqual(set(lex),
                         {"P1", "P2", self.SCAN_PURPOSE, "kw:tanaka", "kw:taro"})
        raw = self.raw("lexicon.json")
        for frag in ["minato", "090", "1111"]:
            self.assertNotIn(frag.encode(), raw)

    def test_S8_all_three_together_work(self):
        sk = self.store.issue_search_key(self.SCAN_PURPOSE)
        self.assertEqual(len(self.store.search("tanaka", sk, now=T0)), 5)


class TestAnchors(Base):
    """アンカーと時間防御: 外すのは即時、付け足しは待ち。両側そろって初めて結ばれる。"""

    def test_A1_narrow_takes_effect_at_once(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.store.narrow(item_of(key), "P1")
        self.assertIsNone(self.store.open(key, now=T0))
        self.assertEqual(self.store.search("tanaka", sk, now=T0), [])

    def test_A2_widen_waits(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        self.store.widen(item_of(key), "P2", now=T0)
        sk2 = self.store.issue_search_key("P2")
        # 待ちの間は、まだ効かない
        self.assertEqual(self.store.search("tanaka", sk2, now=T0), [])
        # 待ちが明ければ効く
        later = T0 + WAIT
        self.assertEqual(self.store.search("tanaka", sk2, now=later), [item_of(key)])

    def test_A3_widen_item_side_only_is_not_searchable(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        self.store.widen(item_of(key), "P2", now=T0, side="item")
        sk2 = self.store.issue_search_key("P2")
        self.assertEqual(self.store.search("tanaka", sk2, now=T0 + WAIT), [])

    def test_A4_widen_link_side_only_is_searchable_but_does_not_open(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        self.store.widen(item_of(key), "P2", now=T0, side="link")
        sk2 = self.store.issue_search_key("P2")
        later = T0 + WAIT
        self.assertEqual(self.store.search("tanaka", sk2, now=later), [item_of(key)])
        # P2 の開封カギは存在しない(アイテムの側に P2 のアンカーが無い)
        p2_key = key.replace(key.split(":")[0], self.store.lex.symbol("P2"))
        self.assertIsNone(self.store.open(p2_key, now=later))

    def test_A5_widen_unregistered_purpose_raises(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        with self.assertRaises(ValueError):
            self.store.widen(item_of(key), "unknown", now=T0)

    def test_A6_narrow_unknown_purpose_is_a_no_op(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        self.store.narrow(item_of(key), "unknown")
        self.assertEqual(self.store.open(key, now=T0), b"abc")

    def test_A7_widen_does_not_duplicate_an_existing_anchor(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        self.store.widen(item_of(key), "P1", now=T0)
        self.assertEqual(self.store.open(key, now=T0), b"abc")  # 待ちで塞がれない


class TestKeys(Base):
    """鍵は保険。守りの本体は分離であって、鍵ではない。"""

    def test_K1_no_master_key_blocks_read_and_write(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        sk = self.store.issue_search_key("P1")
        self.store.close()
        nokey = BoxStore(self.root)  # master_keyを渡さない
        for call in (lambda: nokey.put(b"x", "P1", [], now=T0),
                     lambda: nokey.open(key, now=T0),
                     lambda: nokey.search("tanaka", sk, now=T0),
                     lambda: nokey.issue_search_key("P1")):
            with self.assertRaises(RuntimeError):
                call()
        nokey.close()
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_K2_no_master_key_still_allows_maintenance(self):
        self.store.put(b"abc", "P1", [], now=T0)
        self.store.close()
        nokey = BoxStore(self.root)
        nokey.shuffle()          # 鍵が無くてもできる(中身には触らない)
        nokey.compact()
        nokey.register_purpose("P3")
        nokey.close()
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_K3_garbage_search_key_finds_nothing(self):
        self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        for bad in ["", "no-colon", "ffff:" + "00" * 16, self.store.lex.symbol("P1") + ":zz"]:
            self.assertEqual(self.store.search("tanaka", bad, now=T0), [])

    def test_K4_reissuing_a_search_key_kills_the_old_one(self):
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        old = self.store.issue_search_key("P1")
        new = self.store.issue_search_key("P1")
        self.assertEqual(self.store.search("tanaka", old, now=T0), [])
        self.assertEqual(self.store.search("tanaka", new, now=T0), [item_of(key)])

    def test_K5_update_kills_the_old_open_key(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        new_key = self.store.update(key, b"xyz", now=T0)
        self.assertIsNone(self.store.open(key, now=T0))
        self.assertEqual(self.store.open(new_key, now=T0), b"xyz")

    def test_K6_stale_open_key_cannot_delete(self):
        key = self.store.put(b"abc", "P1", [], now=T0)
        new_key = self.store.update(key, b"xyz", now=T0)
        self.assertFalse(self.store.delete(key))
        self.assertTrue(self.store.delete(new_key))

    def test_K7_another_master_key_cannot_open_or_search(self):
        """違う鍵では開けない。以前は黙って None と [] を返していたが、
        取り違えに気づけないので、開いた時点で止めるようにした。"""
        self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        self.store.close()
        with self.assertRaises(ValueError) as cm:
            BoxStore(self.root, master_key=generate_master_key())
        self.assertIn("rekey", str(cm.exception))        # 入れ替え方を案内する
        self.store = BoxStore(self.root, master_key=self.mk)   # 正しい鍵なら開く

    def test_K8_the_writer_holds_no_key_at_all(self):
        """取り込みの窓口は master_key を受け取らない(持ち出し用の媒体に秘密を載せない)。"""
        self.assertFalse(hasattr(self.store.writer, "keys"))
        vault, linker, lex = self.store.vault, self.store.linker, self.store.lex
        writer = BoxWriter(vault, linker, lex)          # 鍵を渡さずに作れる
        item_id = writer.put(b"abc", "P1", ["tanaka"], now=T0)
        self.assertEqual(len(item_id), 12)              # item_id(hex)が返るだけ
        self.assertNotIn(":", item_id)                  # 開封カギではない

    def test_K9_garbage_open_key_opens_nothing(self):
        self.store.put(b"abc", "P1", [], now=T0)
        for bad in ["", "a:b", "ff:" + "00" * 16 + ":" + "11" * 6]:
            self.assertIsNone(self.store.open(bad, now=T0))


class TestMaintenance(Base):
    """箱のファイルだけを開く保守用の入り口と、区画の大きさの保存。"""

    def box_path(self):
        return os.path.join(self.root, "boxes.db")

    def test_M1_geometry_is_stored_in_the_box_file(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as d:
            made = BoxStore(d, master_key=self.mk, sub_slot_size=32, sub_slots_per_box=8)
            made.close()
            again = BoxStore(d, master_key=self.mk)  # 値を渡さずに開き直す
            self.assertEqual((again.sub_slot_size, again.sub_slots_per_box), (32, 8))
            again.close()
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_M2_wrong_geometry_is_refused_not_silently_used(self):
        self.store.put(b"abc", "P1", [], now=T0)
        self.store.close()
        with self.assertRaises(ValueError):
            BoxStore(self.root, master_key=self.mk, sub_slot_size=32)
        with self.assertRaises(ValueError):
            BoxVault(os.path.join(self.root, "boxes.db"), sub_slots_per_box=8)
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_M3_maintenance_needs_only_the_box_file(self):
        keys = [self.store.put(bytes([i]), "P1", ["tanaka"], now=T0)
                for i in range(SUB_SLOTS_PER_BOX * 2)]
        for key in keys[::2]:
            self.store.delete(key)
        self.store.close()

        # 糸も語彙表もmaster_keyも渡さず、箱のファイルだけを開いて整理する
        m = BoxMaintenance(self.box_path())
        before = m.stats()
        m.shuffle()
        m.compact()
        after = m.stats()
        m.close()
        self.assertLess(after["boxes"], before["boxes"])
        self.assertEqual(after["items"], before["items"])
        self.assertEqual(after["sub_slot_size"], self.store.sub_slot_size)

        # 整理した後も、三つ揃えば今まで通り読める
        self.store = BoxStore(self.root, master_key=self.mk)
        sk = self.store.issue_search_key("P1")
        self.assertEqual(sorted(self.store.search("tanaka", sk, now=T0)),
                         sorted(item_of(k) for k in keys[1::2]))
        for key in keys[1::2]:
            self.assertIsNotNone(self.store.open(key, now=T0))

    def test_M4_maintenance_does_not_open_thread_or_lexicon(self):
        self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        self.store.close()
        with tempfile.TemporaryDirectory() as d:
            moved = os.path.join(d, "linker.db")
            shutil.move(os.path.join(self.root, "linker.db"), moved)
            shutil.move(os.path.join(self.root, "lexicon.json"), os.path.join(d, "lexicon.json"))
            m = BoxMaintenance(self.box_path())  # 糸も語彙表も無い状態で開ける
            m.shuffle()
            m.compact()
            self.assertEqual(m.stats()["items"], 1)
            m.close()
            shutil.move(moved, os.path.join(self.root, "linker.db"))
            shutil.move(os.path.join(d, "lexicon.json"), os.path.join(self.root, "lexicon.json"))
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_M5_stats_reports_fill(self):
        for i in range(SUB_SLOTS_PER_BOX):
            self.store.put(bytes([i]), "P1", [], now=T0)
        self.store.close()
        m = BoxMaintenance(self.box_path())
        st = m.stats()
        m.close()
        self.assertEqual(st["items"], SUB_SLOTS_PER_BOX)
        self.assertEqual(st["capacity"], SUB_SLOTS_PER_BOX)
        self.assertEqual(st["fill"], 1.0)
        self.store = BoxStore(self.root, master_key=self.mk)


class TestPlacement(Base):
    """三つの置き場を、別々の場所に置き分けられること。"""

    def test_P1_three_places_in_three_directories(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as d:
            paths = {k: os.path.join(d, k, f"{k}.db" if k != "lexicon" else "lexicon.json")
                     for k in ("boxes", "linker", "lexicon")}
            s = BoxStore(master_key=self.mk, sub_slot_size=SUB_SLOT_SIZE,
                         sub_slots_per_box=SUB_SLOTS_PER_BOX, boxes_path=paths["boxes"],
                         linker_path=paths["linker"], lexicon_path=paths["lexicon"])
            s.register_purpose("P1")
            key = s.put(b"abc", "P1", ["tanaka"], now=T0)
            sk = s.issue_search_key("P1")
            self.assertEqual(s.search("tanaka", sk, now=T0), [item_of(key)])
            self.assertEqual(s.open(key, now=T0), b"abc")
            s.close()
            for p in paths.values():          # 3つとも、指定した別々の場所にできている
                self.assertTrue(os.path.exists(p), p)
            # 同じ場所を開き直しても、そのまま使える
            again = BoxStore(master_key=self.mk, boxes_path=paths["boxes"],
                             linker_path=paths["linker"], lexicon_path=paths["lexicon"])
            self.assertEqual(again.open(key, now=T0), b"abc")
            again.close()
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_P2_root_and_overrides_can_be_mixed(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as d:
            far = os.path.join(d, "elsewhere", "linker.db")
            s = BoxStore(os.path.join(d, "root"), master_key=self.mk, linker_path=far,
                         sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
            s.register_purpose("P1")
            key = s.put(b"abc", "P1", ["tanaka"], now=T0)
            s.close()
            self.assertTrue(os.path.exists(far))                       # 糸だけ別の場所
            self.assertTrue(os.path.exists(os.path.join(d, "root", "boxes.db")))
            self.assertFalse(os.path.exists(os.path.join(d, "root", "linker.db")))
        self.store = BoxStore(self.root, master_key=self.mk)

    def test_P3_paths_are_reported(self):
        self.assertEqual(set(self.store.paths), {"boxes", "linker", "lexicon"})
        self.assertEqual(self.store.paths["boxes"], os.path.join(self.root, "boxes.db"))

    def test_P4_incomplete_placement_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                BoxStore(boxes_path=os.path.join(d, "boxes.db"))  # rootも他の2つも無い

    def test_P5_maintenance_works_on_a_separately_placed_box_file(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as d:
            box = os.path.join(d, "boxes_only", "boxes.db")
            s = BoxStore(os.path.join(d, "rest"), master_key=self.mk, boxes_path=box,
                         sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
            s.register_purpose("P1")
            keys = [s.put(bytes([i]), "P1", [], now=T0) for i in range(SUB_SLOTS_PER_BOX * 2)]
            for k in keys[::2]:
                s.delete(k)
            s.close()
            m = BoxMaintenance(box)       # 箱のファイルだけ(別の場所にある)を開く
            m.compact()
            self.assertEqual(m.stats()["items"], SUB_SLOTS_PER_BOX)
            m.close()
        self.store = BoxStore(self.root, master_key=self.mk)


class TestRoutes(Base):
    """介入ルートごとの窓口。要る置き場だけを持ち、外側のことは手順として持たない。"""

    def places(self):
        return (self.store.vault, self.store.linker, self.store.lex, self.store.keys)

    def test_R1_purposes_holds_only_the_lexicon(self):
        p = BoxPurposes(self.store.lex)
        self.assertFalse(hasattr(p, "vault"))
        self.assertFalse(hasattr(p, "linker"))
        self.assertFalse(hasattr(p, "keys"))
        p.register("P9")
        self.assertIn("P9", p.names())

    def test_R2_purposes_works_without_master_key(self):
        p = BoxPurposes(self.store.lex)   # 鍵を渡していない
        p.register("P9")
        p.rename("P9", "P9new")
        self.assertIn("P9new", p.names())

    def test_R3_reader_has_no_write_verbs(self):
        vault, linker, lex, keys = self.places()
        r = BoxReader(vault, linker, lex, keys)
        for verb in ("put", "delete", "register", "rename", "issue", "narrow", "widen"):
            self.assertFalse(hasattr(r, verb), verb)

    def test_R4_writer_has_no_read_verbs(self):
        vault, linker, lex, _ = self.places()
        w = BoxWriter(vault, linker, lex)
        for verb in ("search", "open", "delete", "register", "issue", "issue_open_key"):
            self.assertFalse(hasattr(w, verb), verb)

    def test_R5_eraser_has_no_lexicon(self):
        vault, linker, _, keys = self.places()
        e = BoxEraser(vault, linker, keys)
        self.assertFalse(hasattr(e, "lex"))      # 用途の定義には触れない

    def test_R6_consent_needs_no_master_key(self):
        vault, linker, lex, _ = self.places()
        c = BoxConsent(vault, linker, lex)       # 鍵を渡さない
        key = self.store.put(b"abc", "P1", ["tanaka"], now=T0)
        c.narrow(item_of(key), "P1")
        self.assertIsNone(self.store.open(key, now=T0))

    def test_R7_writer_and_reader_can_be_held_separately(self):
        """取り込みだけの窓口と、読み出しだけの窓口を、別々に作って使う。"""
        vault, linker, lex, keys = self.places()
        BoxPurposes(lex).register("P9")
        writer = BoxWriter(vault, linker, lex)                # 鍵を持たない
        reader = BoxReader(vault, linker, lex, keys)
        issuer = BoxKeyIssuer(linker, lex, keys)

        item_id = writer.put(b"abc", "P9", ["tanaka"], now=T0)  # 書く側(item_idだけ返る)
        sk = issuer.issue("P9")                                 # 配る側
        self.assertEqual(reader.search("tanaka", sk, now=T0), [item_id])
        key = reader.issue_open_key(item_id, "P9")              # 受け取り証は読み出し側が発行
        self.assertEqual(reader.open(key, now=T0), b"abc")

    def test_R8_key_issuer_cannot_read_or_write(self):
        vault, linker, lex, keys = self.places()
        issuer = BoxKeyIssuer(linker, lex, keys)
        self.assertFalse(hasattr(issuer, "vault"))   # 箱を持たない=断片に届かない
        for verb in ("search", "open", "put", "delete"):
            self.assertFalse(hasattr(issuer, verb), verb)

    def test_R9_store_exposes_every_route(self):
        for name in ("purposes", "key_issuer", "writer", "reader", "consent", "eraser"):
            self.assertTrue(hasattr(self.store, name), name)

    def test_R10_the_write_route_works_without_a_key(self):
        """鍵が無くても取り込みはできる(書き込み側に秘密が要らない)。
        一方、全部入りの窓口は受け取り証まで出すので、鍵が無ければ書く前に止まる。"""
        self.store.close()
        nokey = BoxStore(self.root)
        item_id = nokey.writer.put(b"x", "P1", [], now=T0)   # 鍵なしで書ける
        self.assertEqual(len(item_id), 12)
        nokey.purposes.register("P9")                         # 鍵の要らないルートも動く
        with self.assertRaises(RuntimeError):                 # 受け取り証は出せない
            nokey.reader.issue_open_key(item_id, "P1")
        with self.assertRaises(RuntimeError):
            nokey.put(b"y", "P1", [], now=T0)
        nokey.close()
        self.store = BoxStore(self.root, master_key=self.mk)


class TestOptimizeSetting(Base):
    """キーワード記号の共有(最適化)の設定。既定はアリ、設定でナシを選べる。"""

    def build(self, shared, root=None):
        root = root or tempfile.mkdtemp()
        st = new_store(root, self.mk, shared_keyword_symbols=shared)
        st.register_purpose("P1")
        return st, root

    def test_N1_default_is_optimized(self):
        self.assertTrue(self.store.shared_keyword_symbols)

    def test_N2_setting_is_remembered_by_the_file(self):
        st, root = self.build(False)
        st.close()
        again = BoxStore(root, master_key=self.mk)      # 設定を渡さずに開き直す
        self.assertFalse(again.shared_keyword_symbols)
        again.close()
        shutil.rmtree(root, ignore_errors=True)

    def test_N3_conflicting_setting_is_refused(self):
        st, root = self.build(False)
        st.close()
        with self.assertRaises(ValueError):
            BoxStore(root, master_key=self.mk, shared_keyword_symbols=True)
        shutil.rmtree(root, ignore_errors=True)

    def test_N4_both_settings_give_the_same_search_result(self):
        for shared in (True, False):
            st, root = self.build(shared)
            keys = [st.put(bytes([i]), "P1", ["tanaka"], now=T0) for i in range(5)]
            sk = st.issue_search_key("P1")
            self.assertEqual(sorted(st.search("tanaka", sk, now=T0)),
                             sorted(item_of(k) for k in keys), f"shared={shared}")
            st.close()
            shutil.rmtree(root, ignore_errors=True)

    def test_N5_unoptimized_leaves_no_shared_symbol(self):
        st, root = self.build(False)
        for i in range(5):
            st.put(bytes([i]), "P1", ["tanaka"], now=T0)
        rows = st.linker.db.execute(
            "SELECT kw_sym, COUNT(*) FROM links GROUP BY kw_sym").fetchall()
        self.assertEqual(len(rows), 5)                   # 5行に5記号
        self.assertTrue(all(n == 1 for _, n in rows))    # 束ねる記号は無い
        st.close()
        shutil.rmtree(root, ignore_errors=True)

    def test_N6_optimized_shares_one_symbol(self):
        st, root = self.build(True)
        for i in range(5):
            st.put(bytes([i]), "P1", ["tanaka"], now=T0)
        rows = st.linker.db.execute(
            "SELECT kw_sym, COUNT(*) FROM links GROUP BY kw_sym").fetchall()
        self.assertEqual(len(rows), 1)                   # 5行が1記号を共有
        self.assertEqual(rows[0][1], 5)
        st.close()
        shutil.rmtree(root, ignore_errors=True)


class TestGeometryChoice(unittest.TestCase):
    """区画の大きさは、既定に頼らず指定する。何を指定するかは測って決める。"""

    FRAGS = [b"a", b"abc", b"abcdef", b"x" * 12, b"y" * 27]

    def test_C1_creating_without_geometry_is_refused(self):
        d = tempfile.mkdtemp()
        try:
            with self.assertRaises(ValueError):
                BoxStore(d, master_key=generate_master_key())
            with self.assertRaises(ValueError):          # 片方だけでも足りない
                BoxStore(d, master_key=generate_master_key(), sub_slot_size=20)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_C2_reopening_needs_no_geometry(self):
        d = tempfile.mkdtemp()
        mk = generate_master_key()
        try:
            st = new_store(d, mk)
            st.close()
            again = BoxStore(d, master_key=mk)           # ファイルが覚えている
            self.assertEqual(again.vault.sub_slot_size, SUB_SLOT_SIZE)
            again.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_C3_measure_reports_without_deciding(self):
        m = measure_fragments(self.FRAGS)
        self.assertEqual((m["count"], m["min"], m["max"]), (5, 1, 27))
        for row in m["table"]:
            fits = [v for v in self.FRAGS if len(v) <= row["sub_slot_size"] - 1]
            self.assertEqual(row["rejected"], len(self.FRAGS) - len(fits))

    def test_C4_size_for_zero_drop_fits_everything(self):
        size = size_for(self.FRAGS)
        self.assertEqual(size, 28)                        # 最大27 + 長さ1バイト
        d = tempfile.mkdtemp()
        try:
            st = BoxStore(d, master_key=generate_master_key(),
                          sub_slot_size=size, sub_slots_per_box=4)
            st.register_purpose("P1")
            for v in self.FRAGS:                          # 全部入る
                st.put(v, "P1", ["kw"], now=T0)
            st.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_C5_dropping_some_gives_a_smaller_slot(self):
        """捨ててよい割合を上げるほど、区画は小さくなる(単調)。"""
        sizes = [size_for(self.FRAGS, d) for d in (0, 20, 40, 60)]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        self.assertLess(sizes[-1], sizes[0])

    def test_C6_dropped_fragments_are_refused_not_truncated(self):
        """捨てる側に回った断片は、切り詰められず、入らないと言って止まる。"""
        size = size_for(self.FRAGS, 40)                   # 長い断片は入らない大きさ
        d = tempfile.mkdtemp()
        try:
            st = BoxStore(d, master_key=generate_master_key(),
                          sub_slot_size=size, sub_slots_per_box=4)
            st.register_purpose("P1")
            with self.assertRaises(ValueError):
                st.put(b"y" * 27, "P1", ["kw"], now=T0)
            st.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_C7_bad_drop_pct_is_refused(self):
        for bad in (-1, 100, 150):
            with self.assertRaises(ValueError):
                size_for(self.FRAGS, bad)
        with self.assertRaises(ValueError):
            size_for([])


class TestReconcile(Base):
    """置き場をまたぐ半端な状態を、見つけられるか(直すかどうかは呼ぶ側が決める)。"""

    def crashed_put(self):
        """取り込みの途中(箱だけ確定・糸は未確定)で落ちた状態を作り、item_id を返す。"""
        self.store.close()
        v = BoxVault(os.path.join(self.root, "boxes.db"))
        lk = BoxLinker(os.path.join(self.root, "linker.db"))
        lex = Lexicon(os.path.join(self.root, "lexicon.json"))
        item_id = v.put(b"orphan", [(lex.symbol("P1"), T0)], os.urandom(8))
        v.mark_pending(item_id, 1)
        v.commit()                      # 箱の側だけ確定
        lk.db.close()
        v.close()
        self.store = BoxStore(self.root, master_key=self.mk)
        return item_id.hex()

    def test_D1_clean_store_reports_nothing(self):
        self.store.put(b"a", "P1", ["kw"], now=T0)
        r = self.store.reconcile.scan()
        self.assertEqual((r["unfinished"], r["stale_mark"], r["dangling"], r["anchor_gaps"]),
                         ([], [], [], []))

    def test_D2_keywordless_item_is_not_an_error(self):
        """keywords なしの断片は正当。数だけ出して、事故とは呼ばない。"""
        self.store.put(b"a", "P1", [], now=T0)
        r = self.store.reconcile.scan()
        self.assertEqual(r["linkless"], 1)
        self.assertEqual(r["unfinished"], [])

    def test_D3_crashed_put_is_identified(self):
        item_hex = self.crashed_put()
        r = self.store.reconcile.scan()
        self.assertEqual(r["unfinished"], [(item_hex, 1, 0)])

    def test_D4_orphan_cannot_be_found_by_search(self):
        """孤児は検索に出てこない——だから照合が要る。"""
        item_hex = self.crashed_put()
        sk = self.store.issue_search_key("P1")
        self.assertNotIn(item_hex, self.store.search("kw", sk, now=T0))

    def test_D5_dropping_the_orphan_clears_the_mark_too(self):
        item_hex = self.crashed_put()
        self.store.reconcile.drop_item(item_hex)
        r = self.store.reconcile.scan()
        self.assertEqual(r["unfinished"], [])
        self.assertIsNone(self.store.vault.get(bytes.fromhex(item_hex)))

    def test_D6_stale_mark_is_told_apart_from_unfinished(self):
        """糸は書けていて記録だけ残った場合は、消すのではなく記録を片付ける。"""
        key = self.store.put(b"a", "P1", ["kw"], now=T0)
        item_hex = item_of(key)
        self.store.vault.mark_pending(bytes.fromhex(item_hex), 1)
        self.store.vault.commit()
        r = self.store.reconcile.scan()
        self.assertEqual((r["stale_mark"], r["unfinished"]), ([item_hex], []))
        self.store.reconcile.clear_mark(item_hex)
        self.assertEqual(self.store.reconcile.scan()["stale_mark"], [])
        sk = self.store.issue_search_key("P1")
        self.assertIn(item_hex, self.store.search("kw", sk, now=T0))   # 中身は無事

    def test_D7_dangling_link_is_reported(self):
        key = self.store.put(b"a", "P1", ["kw"], now=T0)
        item_hex = item_of(key)
        self.store.vault.delete(bytes.fromhex(item_hex))    # 糸を残したまま箱から消す
        self.store.vault.commit()
        r = self.store.reconcile.scan()
        self.assertEqual(len(r["dangling"]), 1)
        kw_sym, seq, got = r["dangling"][0]
        self.assertEqual(got, item_hex)
        self.store.reconcile.drop_link(kw_sym, seq)
        self.assertEqual(self.store.reconcile.scan()["dangling"], [])

    def test_D8_one_sided_anchor_is_reported_not_fixed(self):
        """side="item" は正当な使い方なので、報告だけして直さない。"""
        key = self.store.put(b"a", "P1", ["kw"], now=T0)
        self.store.widen(item_of(key), "P2", now=T0, side="item")
        gaps = self.store.reconcile.scan()["anchor_gaps"]
        self.assertEqual(len(gaps), 1)
        item_hex, _, _, box_only, link_only = gaps[0]
        self.assertEqual((item_hex, link_only), (item_of(key), []))
        self.assertEqual(len(box_only), 1)          # 箱の側にだけアンカーがある
        self.assertEqual(self.store.reconcile.scan()["anchor_gaps"], gaps)   # 直っていない

    def test_D9_reconcile_holds_no_lexicon_and_no_key(self):
        """語彙表と鍵は持たない(用途名もキーワード名も読めず、カギも作れない)。"""
        rec = self.store.reconcile
        self.assertFalse(hasattr(rec, "lex"))
        self.assertFalse(hasattr(rec, "keys"))
        self.assertEqual(sorted(k for k in vars(rec)), ["linker", "vault"])


class TestIntentSetting(Base):
    """取り込みの途中で落ちたことを記録するか(既定は記録する)。"""

    def fresh(self, **kw):
        d = tempfile.mkdtemp()
        st = BoxStore(d, master_key=self.mk, sub_slot_size=SUB_SLOT_SIZE,
                      sub_slots_per_box=SUB_SLOTS_PER_BOX, **kw)
        st.register_purpose("P1")
        return st, d

    def test_T1_default_is_recording(self):
        self.assertTrue(self.store.vault.record_intent)

    def test_T2_can_be_turned_off(self):
        st, d = self.fresh(record_intent=False)
        try:
            key = st.put(b"a", "P1", ["kw"], now=T0)
            self.assertEqual(st.vault.pending_rows(), [])      # 記録しない
            sk = st.issue_search_key("P1")
            self.assertIn(item_of(key), st.search("kw", sk, now=T0))   # 読み書きは同じ
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_T3_setting_is_remembered(self):
        st, d = self.fresh(record_intent=False)
        st.close()
        try:
            again = BoxStore(d, master_key=self.mk)
            self.assertFalse(again.vault.record_intent)
            again.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_T4_setting_can_be_changed_later(self):
        """区画の大きさと違い、後から変えてよい(食い違っても読み書きは壊れないため)。"""
        st, d = self.fresh(record_intent=False)
        st.close()
        try:
            on = BoxStore(d, master_key=self.mk, record_intent=True)
            self.assertTrue(on.vault.record_intent)
            on.close()
            again = BoxStore(d, master_key=self.mk)
            self.assertTrue(again.vault.record_intent)        # 変更が残っている
            again.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_T5_scan_tells_you_the_setting(self):
        """記録を切った店では unfinished が常に空。空=事故なし と読み違えないため。"""
        st, d = self.fresh(record_intent=False)
        try:
            st.put(b"a", "P1", ["kw"], now=T0)
            r = st.reconcile.scan()
            self.assertFalse(r["record_intent"])
            self.assertEqual(r["unfinished"], [])
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)
        self.assertTrue(self.store.reconcile.scan()["record_intent"])

    def test_T6_without_the_record_a_crash_is_indistinguishable(self):
        """記録を切ると、事故の孤児と keywords なしの断片が見分けられない。"""
        st, d = self.fresh(record_intent=False)
        try:
            st.put(b"legit", "P1", [], now=T0)         # 正当に糸を持たない断片
            st.close()
            v = BoxVault(os.path.join(d, "boxes.db"))
            v.put(b"orphan", [(Lexicon(os.path.join(d, "lexicon.json")).symbol("P1"), T0)],
                  os.urandom(8))                        # 事故の孤児(記録なし)
            v.commit()
            v.close()
            st = BoxStore(d, master_key=self.mk)
            r = st.reconcile.scan()
            self.assertEqual(r["unfinished"], [])       # 事故が見えない
            self.assertEqual(r["linkless"], 2)          # 2件あるが、どちらが事故かは判らない
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_T7_read_only_cannot_change_it(self):
        st, d = self.fresh(record_intent=True)
        st.close()
        try:
            with self.assertRaises(ValueError):
                BoxStore(d, master_key=self.mk, read_only=True, record_intent=False)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestPurposeNaming(Base):
    """用途の名前まわり(改名と一覧)。どちらも実害が出ていたので、基準で固定する。"""

    def setUp(self):
        super().setUp()
        self.k1 = self.store.put(b"jinji1", "P1", ["tanaka"], now=T0)
        self.k2 = self.store.put(b"keiri1", "P2", ["suzuki"], now=T0)

    def test_U1_names_lists_purposes_only(self):
        """用途の一覧に、保管した人名(キーワード)を混ぜない。"""
        self.assertEqual(self.store.purposes.names(), ["P1", "P2"])

    def test_U2_rename_to_a_taken_name_is_refused(self):
        with self.assertRaises(ValueError):
            self.store.purposes.rename("P1", "P2")

    def test_U3_refusing_that_rename_prevents_reading_across_purposes(self):
        """許すと、P2の探索カギでP1の断片が読めてしまう。"""
        with self.assertRaises(ValueError):
            self.store.purposes.rename("P1", "P2")
        sk2 = self.store.issue_search_key("P2")
        got = [self.store.open(self.store.reader.issue_open_key(i, "P2"), now=T0)
               for i in self.store.search("tanaka", sk2, now=T0)]
        self.assertNotIn(b"jinji1", got)

    def test_U4_refusing_that_rename_prevents_losing_the_other_purpose(self):
        """許すと、上書きされた側の断片がどの名前からも引けなくなる。"""
        with self.assertRaises(ValueError):
            self.store.purposes.rename("P1", "P2")
        sk2 = self.store.issue_search_key("P2")
        got = [self.store.open(self.store.reader.issue_open_key(i, "P2"), now=T0)
               for i in self.store.search("suzuki", sk2, now=T0)]
        self.assertIn(b"keiri1", got)

    def test_U5_keyword_entries_are_not_purposes(self):
        for pair in (("kw:tanaka", "P3"), ("P1", "kw:x")):
            with self.assertRaises(ValueError):
                self.store.purposes.rename(*pair)

    def test_U6_renaming_to_a_free_name_still_works(self):
        """記号は変わらないので、アンカーもカギも壊れない。"""
        self.store.purposes.rename("P1", "P9")
        self.assertEqual(self.store.purposes.names(), ["P2", "P9"])
        sk = self.store.issue_search_key("P9")
        self.assertIn(item_of(self.k1), self.store.search("tanaka", sk, now=T0))
        self.assertEqual(self.store.open(self.k1, now=T0), b"jinji1")   # 古いカギも効く


class TestGrantIsSeparate(Base):
    """付け足し(widen)を、外す側(narrow)から構造で分けた。"""

    def consent_only(self):
        """鍵を持たない、外す側だけの窓口を作る。"""
        return BoxConsent(BoxVault(os.path.join(self.root, "boxes.db")),
                          BoxLinker(os.path.join(self.root, "linker.db")),
                          Lexicon(os.path.join(self.root, "lexicon.json")))

    def test_V1_consent_has_no_verb_for_widening(self):
        """権限の確認で止めるのではなく、付け足す手順を持たせない。"""
        c = self.consent_only()
        try:
            self.assertFalse(hasattr(c, "widen"))
            self.assertFalse(hasattr(c, "keys"))
            self.assertEqual(sorted(k for k in vars(c)), ["lex", "linker", "vault"])
        finally:
            c.vault.close()
            c.linker.close()

    def test_V2_withdrawing_still_needs_no_key(self):
        """撤回に鍵を要求しない——鍵を持たない相手が撤回できなくなる方が困るため。"""
        key = self.store.put(b"a", "P1", ["kw"], now=T0)
        self.store.close()
        c = self.consent_only()
        try:
            c.narrow(item_of(key), "P1")
        finally:
            c.vault.close()
            c.linker.close()
        self.store = BoxStore(self.root, master_key=self.mk)
        sk = self.store.issue_search_key("P1")
        self.assertNotIn(item_of(key), self.store.search("kw", sk, now=T0))

    def test_V3_widening_without_the_key_is_refused(self):
        key = self.store.put(b"a", "P1", ["kw"], now=T0)
        g = BoxGrant(self.store.vault, self.store.linker, self.store.lex, BoxKeys(None))
        with self.assertRaises(RuntimeError):
            g.widen(item_of(key), "P2", now=T0)

    def test_V4_the_crossing_that_used_to_be_possible_is_closed(self):
        """鍵なしの窓口だけでは、P1の断片をP2の読み手に渡せない。"""
        key = self.store.put(b"jinji", "P1", ["kw"], now=T0)
        g = BoxGrant(self.store.vault, self.store.linker, self.store.lex, BoxKeys(None))
        with self.assertRaises(RuntimeError):
            g.widen(item_of(key), "P2", now=T0)
        sk2 = self.store.issue_search_key("P2")
        self.assertEqual(self.store.search("kw", sk2, now=T0 + WAIT + 1), [])

    def test_V5_with_the_key_it_works_and_still_waits(self):
        """鍵を持っていても、付け足しは待ってから効く(時間防御は残る)。"""
        key = self.store.put(b"a", "P1", ["kw"], now=T0)
        self.store.widen(item_of(key), "P2", now=T0)
        sk2 = self.store.issue_search_key("P2")
        self.assertEqual(self.store.search("kw", sk2, now=T0), [])
        self.assertIn(item_of(key), self.store.search("kw", sk2, now=T0 + WAIT + 1))

    def test_V6_store_exposes_both_routes(self):
        self.assertTrue(hasattr(self.store.consent, "narrow"))
        self.assertTrue(hasattr(self.store.grant, "widen"))
        self.assertFalse(hasattr(self.store.consent, "widen"))


class TestAnchorPlacement(Base):
    """箱の側のアンカーを、そのまま置くか目隠しするか。"""

    def build(self, placement, **kw):
        d = tempfile.mkdtemp()
        st = BoxStore(d, master_key=self.mk, sub_slot_size=SUB_SLOT_SIZE,
                      sub_slots_per_box=SUB_SLOTS_PER_BOX,
                      anchor_placement=placement, **kw)
        st.register_purpose("P1")
        st.register_purpose("P2")
        return st, d

    def box_anchor_syms(self, st):
        return [a[0] for _, ia in st.vault.db.execute("SELECT item_id, anchors FROM items")
                for a in json.loads(ia)]

    def test_W1_default_is_plain(self):
        self.assertEqual(self.store.vault.anchor_placement, "plain")

    def test_W2_plain_keeps_the_writer_and_narrow_keyless(self):
        """既定では、取り込みも撤回も鍵を持たないまま。"""
        self.assertFalse(hasattr(self.store.writer, "keys"))
        self.assertFalse(hasattr(self.store.consent, "keys"))

    def test_W3_plain_lets_the_box_alone_group_by_purpose(self):
        for i in range(6):
            self.store.put(bytes([i]), "P1" if i < 3 else "P2", ["kw"], now=T0)
        self.assertEqual(len(set(self.box_anchor_syms(self.store))), 2)

    def test_W4_blind_makes_every_item_look_different(self):
        st, d = self.build("blind")
        try:
            for i in range(6):
                st.put(bytes([i]), "P1" if i < 3 else "P2", ["kw"], now=T0)
            syms = self.box_anchor_syms(st)
            self.assertEqual(len(syms), 6)
            self.assertEqual(len(set(syms)), 6)          # 塊に戻せない
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_W5_blind_still_reads_and_withdraws_correctly(self):
        st, d = self.build("blind")
        try:
            key = st.put(b"abc", "P1", ["kw"], now=T0)
            self.assertEqual(st.open(key, now=T0), b"abc")
            sk = st.issue_search_key("P1")
            self.assertIn(item_of(key), st.search("kw", sk, now=T0))
            st.narrow(item_of(key), "P1")
            self.assertIsNone(st.open(key, now=T0))      # 撤回が効く
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_W6_blind_requires_the_key_for_writing_and_withdrawing(self):
        """目隠しの代償: 取り込みと撤回にも鍵が要るようになる。"""
        st, d = self.build("blind")
        try:
            self.assertTrue(hasattr(st.writer, "keys"))
            self.assertTrue(hasattr(st.consent, "keys"))
            st.close()
            nokey = BoxStore(d)                          # master_key を渡さない
            try:
                with self.assertRaises(RuntimeError):
                    nokey.writer.put(b"x", "P1", ["kw"], now=T0)
            finally:
                nokey.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_W7_setting_is_remembered_and_conflicts_are_refused(self):
        st, d = self.build("blind")
        st.close()
        try:
            again = BoxStore(d, master_key=self.mk)
            self.assertEqual(again.vault.anchor_placement, "blind")
            again.close()
            with self.assertRaises(ValueError):
                BoxStore(d, master_key=self.mk, anchor_placement="plain")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_W8_scan_says_whether_anchors_could_be_compared(self):
        """目隠しの箱では照合がアンカーを比べられない。空=食い違いなし と読ませない。"""
        st, d = self.build("blind")
        try:
            st.put(b"abc", "P1", ["kw"], now=T0)
            r = st.reconcile.scan()
            self.assertFalse(r["anchor_gaps_checked"])
            self.assertEqual(r["anchor_gaps"], [])
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)
        self.assertTrue(self.store.reconcile.scan()["anchor_gaps_checked"])

    def test_W9_unknown_placement_is_refused(self):
        d = tempfile.mkdtemp()
        try:
            with self.assertRaises(ValueError):
                BoxStore(d, master_key=self.mk, sub_slot_size=SUB_SLOT_SIZE,
                         sub_slots_per_box=SUB_SLOTS_PER_BOX, anchor_placement="nope")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestRekey(Base):
    """master_key の入れ替え。鍵違いは開いた時点で止め、入れ替えは rekey() を通す。"""

    def filled(self, placement="plain", n=6):
        d = tempfile.mkdtemp()
        old = generate_master_key()
        st = BoxStore(d, master_key=old, sub_slot_size=SUB_SLOT_SIZE,
                      sub_slots_per_box=SUB_SLOTS_PER_BOX, anchor_placement=placement)
        st.register_purpose("P1")
        keys = [st.put(bytes([i]), "P1", ["kw"], now=T0) for i in range(n)]
        return st, d, old, keys

    def test_Y1_wrong_key_is_refused_at_open_time(self):
        st, d, _, _ = self.filled()
        st.close()
        try:
            with self.assertRaises(ValueError) as cm:
                BoxStore(d, master_key=generate_master_key())
            self.assertIn("rekey", str(cm.exception))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_Y2_the_key_itself_is_never_in_the_files(self):
        st, d, old, _ = self.filled()
        st.close()
        try:
            for name in os.listdir(d):
                with open(os.path.join(d, name), "rb") as f:
                    raw = f.read()
                self.assertNotIn(old, raw)
                self.assertNotIn(old.hex().encode(), raw)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_Y3_plain_rekey_rewrites_nothing(self):
        """探索トークンも開封トークンも保存していないので、書き直すものは無い。"""
        st, d, _, _ = self.filled("plain")
        try:
            res = st.rekey(generate_master_key())
            self.assertEqual((res["rewritten"], res["unmatched"]), (0, []))
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_Y4_blind_rekey_rewrites_every_anchor(self):
        st, d, _, _ = self.filled("blind", n=6)
        try:
            res = st.rekey(generate_master_key())
            self.assertEqual(res["rewritten"], 6)
            self.assertEqual(res["unmatched"], [])
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_Y5_data_is_still_readable_after_rekey(self):
        for placement in ("plain", "blind"):
            st, d, _, _ = self.filled(placement)
            try:
                st.rekey(generate_master_key())
                sk = st.issue_search_key("P1")
                hits = st.search("kw", sk, now=T0)
                self.assertEqual(len(hits), 6, placement)
                vals = [st.open(st.reader.issue_open_key(i, "P1"), now=T0) for i in hits]
                self.assertEqual(sorted(vals), [bytes([i]) for i in range(6)], placement)
            finally:
                st.close()
                shutil.rmtree(d, ignore_errors=True)

    def test_Y6_keys_issued_before_the_rekey_stop_working(self):
        """それが入れ替えの目的。"""
        for placement in ("plain", "blind"):
            st, d, _, keys = self.filled(placement)
            try:
                sk_old = st.issue_search_key("P1")
                st.rekey(generate_master_key())
                self.assertEqual(st.search("kw", sk_old, now=T0), [], placement)
                self.assertIsNone(st.open(keys[0], now=T0), placement)
            finally:
                st.close()
                shutil.rmtree(d, ignore_errors=True)

    def test_Y7_the_old_key_can_no_longer_open_the_store(self):
        st, d, old, _ = self.filled()
        try:
            st.rekey(generate_master_key())
            st.close()
            with self.assertRaises(ValueError):
                BoxStore(d, master_key=old)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_Y8_every_keyed_route_is_rebuilt(self):
        """1つでも作り直し忘れると、その窓口だけ古い鍵で発行し続けて0件になる。"""
        st, d, _, _ = self.filled()
        try:
            new = generate_master_key()
            st.rekey(new)
            for route in (st.key_issuer, st.reader, st.grant, st.eraser):
                self.assertIs(route.keys.master_key, new)
        finally:
            st.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_Y9_read_only_cannot_rekey(self):
        st, d, old, _ = self.filled()
        st.close()
        try:
            ro = BoxStore(d, master_key=old, read_only=True)
            try:
                with self.assertRaises(ValueError):
                    ro.rekey(generate_master_key())
            finally:
                ro.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestBoxMechanics(Base):
    def test_X1_many_items_share_a_box(self):
        keys = [self.store.put(bytes([i]), "P1", [], now=T0) for i in range(SUB_SLOTS_PER_BOX)]
        boxes = self.store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        self.assertEqual(boxes, 1)
        for i, key in enumerate(keys):
            self.assertEqual(self.store.open(key, now=T0), bytes([i]))

    def test_X2_overflowing_a_box_makes_another(self):
        for i in range(SUB_SLOTS_PER_BOX + 1):
            self.store.put(bytes([i]), "P1", [], now=T0)
        boxes = self.store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        self.assertEqual(boxes, 2)

    def test_X3_value_too_big_for_a_slot_raises(self):
        with self.assertRaises(ValueError):
            self.store.put(b"x" * (self.store.sub_payload_max + 1), "P1", [], now=T0)

    def test_X4_deleted_slot_leaves_no_plaintext(self):
        keep = self.store.put(b"keepme", "P1", [], now=T0)
        gone = self.store.put(b"deleteme", "P1", [], now=T0)
        self.store.delete(gone)
        self.store.vault.commit()
        self.assertNotIn(b"deleteme", self.raw("boxes.db"))
        self.assertEqual(self.store.open(keep, now=T0), b"keepme")

    def test_X5_empty_slots_are_not_zero_filled(self):
        self.store.put(b"a", "P1", [], now=T0)
        payload = self.store.vault.db.execute("SELECT payload FROM boxes").fetchone()[0]
        self.assertEqual(len(payload), self.store.sub_slot_size * SUB_SLOTS_PER_BOX)
        self.assertLess(payload.count(0), len(payload) // 2)

    def test_X6_shuffle_keeps_everything_readable(self):
        keys = [self.store.put(bytes([i]), "P1", [], now=T0) for i in range(20)]
        before = sorted(r[0] for r in self.store.vault.db.execute("SELECT slot FROM boxes"))
        self.store.shuffle()
        after = sorted(r[0] for r in self.store.vault.db.execute("SELECT slot FROM boxes"))
        self.assertEqual(before, after)  # 位置の集合は変わらない(並べ替えただけ)
        for i, key in enumerate(keys):
            self.assertEqual(self.store.open(key, now=T0), bytes([i]))

    def test_X7_compact_reduces_boxes_and_keeps_everything(self):
        keys = [self.store.put(bytes([i]), "P1", [], now=T0)
                for i in range(SUB_SLOTS_PER_BOX * 3)]
        for key in keys[::2]:
            self.store.delete(key)
        before = self.store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        self.store.compact()
        after = self.store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        self.assertLess(after, before)
        for key in keys[1::2]:
            self.assertIsNotNone(self.store.open(key, now=T0))

    def test_X8_compact_keeps_the_thread(self):
        keys = [self.store.put(bytes([i]), "P1", ["tanaka"], now=T0)
                for i in range(SUB_SLOTS_PER_BOX * 2)]
        for key in keys[::2]:
            self.store.delete(key)
        self.store.compact()
        sk = self.store.issue_search_key("P1")
        found = self.store.search("tanaka", sk, now=T0)
        self.assertEqual(sorted(found), sorted(item_of(k) for k in keys[1::2]))


if __name__ == "__main__":
    unittest.main()
