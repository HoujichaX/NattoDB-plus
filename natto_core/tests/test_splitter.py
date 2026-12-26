"""意味の断絶を自動で作る側のテスト。

W系: 割り方の規則(SplitRules)   I系: 取り込みの入り口(BoxIngest)
P系: 別プロセスの取り込み(writer_service)   O系: 読み取り専用で開く(突き抜けを塞ぐ)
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
from natto_core.writer_service import WriterClient  # noqa: E402

T0 = 1_000_000.0

# 区画の大きさに既定値は無いので、テストは自分で決める(推奨値ではない)。
SUB_SLOT_SIZE = 20
SUB_SLOTS_PER_BOX = 12
RULES = {"電話番号": "-",
         "住所": r"re:[^0-9]+|[0-9][0-9-]*",
         "氏名": "re:.{1,2}"}


class TestRules(unittest.TestCase):
    def setUp(self):
        self.rules = SplitRules(RULES)

    def test_W1_separator(self):
        self.assertEqual(self.rules.split("電話番号", "090-1111-2222"),
                         ["090", "1111", "2222"])

    def test_W2_regex(self):
        self.assertEqual(self.rules.split("住所", "港区1-2-3"), ["港区", "1-2-3"])

    def test_W3_callable(self):
        r = SplitRules({"氏名": lambda v: [v[:2], v[2:]]})
        self.assertEqual(r.split("氏名", "田中太郎"), ["田中", "太郎"])

    def test_W4_unknown_kind_cannot_be_split(self):
        with self.assertRaises(ValueError):
            self.rules.split("メモ", "何か")

    def test_W5_value_that_does_not_split_is_refused(self):
        """2つ以上に割れないものは、そのままでは入れられない(意味が断絶していないため)。"""
        with self.assertRaises(ValueError):
            self.rules.split("電話番号", "09011112222")

    def test_W6_empty_pieces_are_dropped(self):
        self.assertEqual(self.rules.split("電話番号", "090--1111"), ["090", "1111"])

    def test_W7_bad_rule_is_refused(self):
        with self.assertRaises(ValueError):
            SplitRules({"X": 123})

    def test_W8_kinds_are_listed(self):
        self.assertEqual(self.rules.kinds(), ["住所", "氏名", "電話番号"])


class IngestBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.mk = generate_master_key()
        s = BoxStore(self.root, master_key=self.mk,
                     sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
        s.register_purpose("P1")
        s.close()
        self.paths = {k: os.path.join(self.root, f) for k, f in
                      [("boxes", "boxes.db"), ("linker", "linker.db"),
                       ("lexicon", "lexicon.json")]}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def ingest_handle(self):
        writer = BoxWriter(BoxVault(self.paths["boxes"]), BoxLinker(self.paths["linker"]),
                           Lexicon(self.paths["lexicon"]))
        return BoxIngest(writer, SplitRules(RULES))

    def read_back(self, keyword):
        rw = BoxStore(self.root, master_key=self.mk)
        sk = rw.issue_search_key("P1")
        rw.close()
        ro = BoxStore(self.root, master_key=self.mk, read_only=True)
        got = sorted(ro.open(ro.reader.issue_open_key(i, "P1"), now=T0).decode()
                     for i in ro.search(keyword, sk, now=T0))
        ro.close()
        return got


class TestIngest(IngestBase):
    def test_I1_value_is_stored_in_pieces(self):
        ing = self.ingest_handle()
        ids = ing.ingest("電話番号", "090-1111-2222", "P1", keywords=["tanaka"], now=T0)
        self.assertEqual(len(ids), 3)
        self.assertEqual(self.read_back("tanaka"), ["090", "1111", "2222"])

    def test_I2_no_verb_for_storing_a_whole_value(self):
        """ingest しか無い。そのまま保管する動詞は、手順として存在しない。"""
        ing = self.ingest_handle()
        for verb in ("put", "store", "write", "search", "open"):
            self.assertFalse(hasattr(ing, verb), verb)

    def test_I3_unknown_kind_cannot_be_ingested(self):
        with self.assertRaises(ValueError):
            self.ingest_handle().ingest("メモ", "何か", "P1", now=T0)

    def test_I4_unsplittable_value_cannot_be_ingested(self):
        with self.assertRaises(ValueError):
            self.ingest_handle().ingest("電話番号", "09011112222", "P1", now=T0)

    def test_I5_keywords_can_be_split_too(self):
        ing = self.ingest_handle()
        ing.ingest("住所", "港区1-2-3", "P1", keywords=["田中太郎"],
                   keyword_kind="氏名", now=T0)
        self.assertEqual(self.read_back("田中"), ["1-2-3", "港区"])
        self.assertEqual(self.read_back("太郎"), ["1-2-3", "港区"])
        self.assertEqual(self.read_back("田中太郎"), [])   # 繋がった形では引けない

    def test_I6_now_is_required(self):
        with self.assertRaises(ValueError):
            self.ingest_handle().ingest("電話番号", "090-1111-2222", "P1", now=None)

    def test_I7_ingest_returns_item_ids_not_open_keys(self):
        ids = self.ingest_handle().ingest("電話番号", "090-1111-2222", "P1", now=T0)
        for i in ids:
            self.assertEqual(len(i), 12)
            self.assertNotIn(":", i)


class TestWriterProcess(IngestBase):
    def setUp(self):
        super().setUp()
        self.rules_path = os.path.join(self.root, "rules.json")
        with open(self.rules_path, "w", encoding="utf-8") as f:
            json.dump(RULES, f, ensure_ascii=False)

    def client(self):
        return WriterClient(self.paths["boxes"], self.paths["linker"],
                            self.paths["lexicon"], self.rules_path)

    def test_P1_ingest_through_a_separate_process(self):
        w = self.client()
        try:
            ids = w.ingest("電話番号", "090-1111-2222", "P1", keywords=["tanaka"], now=T0)
            self.assertEqual(len(ids), 3)
        finally:
            w.close()
        self.assertEqual(self.read_back("tanaka"), ["090", "1111", "2222"])

    def test_P2_client_has_no_read_verbs(self):
        w = self.client()
        try:
            for verb in ("search", "open", "read", "get", "put"):
                self.assertFalse(hasattr(w, verb), verb)
        finally:
            w.close()

    def test_P3_errors_come_back_without_killing_the_process(self):
        w = self.client()
        try:
            with self.assertRaises(RuntimeError):
                w.ingest("メモ", "何か", "P1", now=T0)          # 規則が無い
            ids = w.ingest("電話番号", "090-1111", "P1", now=T0)  # 続けて使える
            self.assertEqual(len(ids), 2)
        finally:
            w.close()

    def test_P4_closing_ends_the_write_path(self):
        w = self.client()
        w.ingest("電話番号", "090-1111", "P1", now=T0)
        w.close()
        self.assertIsNotNone(w.proc.poll())      # 抜いたらプロセスは居ない


class TestReadOnly(IngestBase):
    def test_O1_read_only_store_cannot_write_even_through_the_places(self):
        rw = BoxStore(self.root, master_key=self.mk)
        key = rw.put(b"abc", "P1", ["tanaka"], now=T0)
        rw.close()

        ro = BoxStore(self.root, master_key=self.mk, read_only=True)
        try:
            self.assertEqual(ro.open(key, now=T0), b"abc")      # 読めるが
            with self.assertRaises(sqlite3.OperationalError):   # 突き抜けても書けない
                ro.vault.put(b"x", [("s", T0)], b"12345678")
                ro.vault.commit()
            with self.assertRaises(sqlite3.OperationalError):
                ro.linker.add("kw", b"\x00" * 6, [])
                ro.linker.commit()
            with self.assertRaises(PermissionError):            # 語彙表にも書けない
                ro.register_purpose("P9")
        finally:
            ro.close()

    def test_O2_read_only_needs_an_existing_box_file(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(Exception):
                BoxStore(d, master_key=self.mk, read_only=True)

    def test_O3_maintenance_cannot_run_read_only(self):
        """整理は書き込みなので、読み取り専用では通らない。"""
        rw = BoxStore(self.root, master_key=self.mk)
        rw.put(b"abc", "P1", [], now=T0)
        rw.close()
        ro = BoxStore(self.root, master_key=self.mk, read_only=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                ro.shuffle()
        finally:
            ro.close()


if __name__ == "__main__":
    unittest.main()
