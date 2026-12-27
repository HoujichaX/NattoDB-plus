"""置き場を通信の先に置けるか(1行1件のJSON をソケットに載せる)。

基準は走らせる前に固定する:
 N1 設定の受け渡し: 接続したとき、窓口が読む設定(寸法・anchor_placement など)が
    通信の先から取れる。
 N2 手順の往復: 箱・糸・語彙表の手順が、手元のときと同じ形で返る(bytes は bytes、
    アンカーはタプルの並び)。
 N3 線に出していないもの: 置き場の内側に手を伸ばす手順(_read_sub など)はサーバーが
    拒み、クライアントにも生えていない。
 N4 窓口は見分けない: BoxStore に通信の先を渡しても、put → search → open → narrow が
    手元のときと同じ結果になる。
 N5 置き場ごとに選べる: 三つのうち任意の組み合わせを通信の先にできる。
 N6 食い違う設定: 通信の先の置き場に、こちらから寸法や設定を渡そうとすると断る。
 N7 つながりが切れたとき: つながりが無くなった後に呼ぶと、黙って間違った答えを返さず
    に止まる。※当初「サーバーを shutdown したら止まる」と書いていたが、これは誤り
    だった——shutdown は待ち受けを止めるだけで、既に繋がっている相手は切らない
    (実測で確認)。切れた状態そのもので測る形に直した。
 N8 順番に通す: つながりが複数あっても、置き場に触るのは1件ずつ。
 N12 長い手順の待ち時間切れ: 待ちきれずに切れたら、何が起きたか(向こう側ではまだ
     走っているかもしれないこと、繋ぎ直す必要があること)が判る形で止まる。
 N13 切れたつながりは使い回さない: 待ち時間切れの後に呼ぶと、遅れて届いた答えを
     次の呼び出しの答えとして返さずに断る。
 N14 待ち時間は伸ばせる: set_timeout で伸ばせば、長い手順も通る。
 N15 相手が消えたとき: サーバーは騒がずに終い、次のつながりを受けられる。
 N16 向こう側は走り切る: 待ち時間が切れても、手順は向こう側で終わっていることがある
     (だからエラーで「まだ走っているかもしれない」と告げる)。
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from natto_core.boxplus import (BoxLinker, BoxStore, BoxVault,  # noqa: E402
                                generate_master_key)
from natto_core.core import Lexicon, WAIT  # noqa: E402
from natto_core.place_service import (PlaceServer, RemoteLexicon,  # noqa: E402
                                      RemoteLinker, RemoteVault, handle_line)

T0 = 1_000_000.0
SUB_SLOT_SIZE = 20
SUB_SLOTS_PER_BOX = 12


class Base(unittest.TestCase):
    """手元に三つ作ってから、指定した置き場だけをソケットの先に立てる。"""

    SERVE = ("vault", "linker", "lexicon")

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.mk = generate_master_key()
        s = BoxStore(self.root, master_key=self.mk, sub_slot_size=SUB_SLOT_SIZE,
                     sub_slots_per_box=SUB_SLOTS_PER_BOX)
        s.register_purpose("P1")
        s.register_purpose("P2")
        s.close()
        self.places, self.servers, self.addr = {}, {}, {}
        for kind, fn in (("vault", "boxes.db"), ("linker", "linker.db"),
                         ("lexicon", "lexicon.json")):
            if kind not in self.SERVE:
                continue
            path = os.path.join(self.root, fn)
            place = (BoxVault(path, shared=True) if kind == "vault" else
                     BoxLinker(path, shared=True) if kind == "linker" else Lexicon(path))
            srv = PlaceServer(place, kind)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.places[kind], self.servers[kind] = place, srv
            self.addr[kind] = srv.address

    def tearDown(self):
        for srv in self.servers.values():
            srv.shutdown()
            srv.server_close()
        for place in self.places.values():
            if hasattr(place, "close"):
                place.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def store(self, **kw):
        """通信の先に立てた置き場は at= で、立てていない置き場は path= で渡す。"""
        for kind, key, fn in (("vault", "boxes", "boxes.db"),
                              ("linker", "linker", "linker.db"),
                              ("lexicon", "lexicon", "lexicon.json")):
            if kind in self.addr:
                kw.setdefault(f"{key}_at", self.addr[kind])
            else:
                kw.setdefault(f"{key}_path", os.path.join(self.root, fn))
        return BoxStore(master_key=self.mk, **kw)


class TestRemotePlaces(Base):

    def test_N1_settings_come_across_on_connect(self):
        rv = RemoteVault(*self.addr["vault"])
        rl = RemoteLinker(*self.addr["linker"])
        try:
            self.assertEqual(rv.sub_slot_size, SUB_SLOT_SIZE)
            self.assertEqual(rv.sub_slots_per_box, SUB_SLOTS_PER_BOX)
            self.assertEqual(rv.anchor_placement, "plain")
            self.assertTrue(rv.record_intent)
            self.assertTrue(rl.shared_keyword_symbols)
        finally:
            rv.close()
            rl.close()

    def test_N2_values_keep_their_shape(self):
        rv = RemoteVault(*self.addr["vault"])
        rl = RemoteLinker(*self.addr["linker"])
        rx = RemoteLexicon(*self.addr["lexicon"])
        try:
            sym = rx.symbol("P1")
            item_id = rv.put(b"minato", [(sym, T0)], os.urandom(8))
            rv.commit()
            self.assertIsInstance(item_id, bytes)          # bytes のまま返る
            value, anchors, salt = rv.get(item_id)
            self.assertEqual(value, b"minato")
            self.assertIsInstance(salt, bytes)
            self.assertIsInstance(anchors[0], tuple)       # アンカーはタプル
            self.assertEqual(anchors, [(sym, T0)])
            rl.add("kw", item_id, [(sym, T0)])
            rl.commit()
            rows = rl.rows("kw")                           # ジェネレータは並びになる
            self.assertEqual(rows, [(0, item_id, [(sym, T0)])])
        finally:
            for r in (rv, rl, rx):
                r.close()

    def test_N3_only_the_listed_verbs_are_on_the_wire(self):
        rv = RemoteVault(*self.addr["vault"])
        try:
            with self.assertRaises(AttributeError):
                rv.all_rows                                 # 糸の手順は箱に生えない
            with self.assertRaises(AttributeError):
                rv.db                                       # 内側は出していない
            with self.assertRaises(RuntimeError):
                rv._call("_read_sub", b"", 0)               # サーバーが拒む
            with self.assertRaises(RuntimeError):
                rv._call("_save")
        finally:
            rv.close()

    def test_N4_routes_cannot_tell_the_difference(self):
        st = self.store()
        try:
            key = st.put(b"minato", "P1", ["tanaka"], now=T0)
            sk = st.issue_search_key("P1")
            self.assertEqual(st.search("tanaka", sk, now=T0), [key.split(":")[2]])
            self.assertEqual(st.open(key, now=T0), b"minato")
            st.narrow(key.split(":")[2], "P1")
            self.assertIsNone(st.open(key, now=T0))         # 撤回も効く
        finally:
            st.close()

    def test_N5_paths_report_where_each_place_is(self):
        st = self.store()
        try:
            for which in ("boxes", "linker", "lexicon"):
                self.assertTrue(st.paths[which].startswith("tcp://"), which)
        finally:
            st.close()

    def test_N6_settings_for_a_remote_place_are_refused(self):
        with self.assertRaises(ValueError):
            self.store(sub_slot_size=32)
        with self.assertRaises(ValueError):
            self.store(anchor_placement="blind")
        with self.assertRaises(ValueError):
            self.store(read_only=True)

    def test_N7_a_broken_link_stops_instead_of_answering_wrong(self):
        rv = RemoteVault(*self.addr["vault"])
        self.assertEqual(rv.counts()["items"], 0)        # 繋がっている間は答える
        rv.close()
        with self.assertRaises((ConnectionError, OSError, ValueError)):
            rv.counts()                                  # 切れた後は止まる

    def test_N7b_shutdown_does_not_cut_an_open_link(self):
        """待ち受けを止めても、既に繋がっている相手は切れない(そういう作り)。"""
        rv = RemoteVault(*self.addr["vault"])
        try:
            self.servers["vault"].shutdown()
            self.assertEqual(rv.counts()["items"], 0)
        finally:
            rv.close()

    def test_N8_several_links_are_served_one_at_a_time(self):
        """つながりが複数でも、置き場に触るのは1件ずつ(数え落ちが出ない)。"""
        rx = RemoteLexicon(*self.addr["lexicon"])
        clients = [RemoteVault(*self.addr["vault"]) for _ in range(4)]
        try:
            sym = rx.symbol("P1")
            made = []
            lock = threading.Lock()

            def work(client, n):
                for i in range(n):
                    item_id = client.put(bytes([i]), [(sym, T0)], os.urandom(8))
                    client.commit()
                    with lock:
                        made.append(item_id)

            threads = [threading.Thread(target=work, args=(c, 5)) for c in clients]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(made), 20)
            self.assertEqual(len(set(made)), 20)            # 取りこぼしも重複も無い
            self.assertEqual(clients[0].counts()["items"], 20)
        finally:
            for c in clients:
                c.close()
            rx.close()


class TestLongVerbs(unittest.TestCase):
    """長くかかる手順を、通信の先で動かしたとき。

    当初は compact を遅い手順として使っていたが、compact を直して速くなったので
    (索引を足して 2万件 10.6秒 → 0.34秒)、わざと待ち時間を切らせる前提が崩れた。
    基準は変えず、時間のかかり方はここで作る——測りたいのは通信の側の振る舞いで、
    どの手順が遅いかではないため。
    """

    class _Slow:
        """呼ぶと止まる置き場(通信の振る舞いだけを見るため)。"""
        read_only = False
        anchor_placement = "plain"
        sub_slot_size = 20
        sub_slots_per_box = 12
        sub_payload_max = 19
        record_intent = True
        key_check = None

        def __init__(self, seconds=3.0):
            self.seconds = seconds
            self.finished = 0

        def compact(self):
            time.sleep(self.seconds)
            self.finished += 1

        def counts(self):
            return {"boxes": 1, "items": 2}

        def commit(self):
            pass

    def setUp(self):
        self.place = self._Slow()
        self.server = PlaceServer(self.place, "vault")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addr = {"vault": self.server.address}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def fill(self, n=0):
        pass

    def test_N12_a_timeout_says_what_happened(self):
        rv = RemoteVault(*self.addr["vault"], timeout=0.2)
        try:
            with self.assertRaises(ConnectionError) as cm:
                rv.compact()
            msg = str(cm.exception)
            self.assertIn("待ち時間切れ", msg)
            self.assertIn("まだ走っている", msg)        # 向こう側の状態について触れる
            self.assertIn("繋ぎ直す", msg)
        finally:
            rv.close()

    def test_N13_a_dead_link_is_not_reused(self):
        """遅れて届いた答えを、次の呼び出しの答えにしない。"""
        rv = RemoteVault(*self.addr["vault"], timeout=0.2)
        try:
            with self.assertRaises(ConnectionError):
                rv.compact()
            self.assertTrue(rv.dead)
            with self.assertRaises(ConnectionError) as cm:
                rv.counts()                              # 中身のある答えを返させない
            self.assertIn("もう使えない", str(cm.exception))
        finally:
            rv.close()

    def test_N14_the_timeout_can_be_raised(self):
        rv = RemoteVault(*self.addr["vault"], timeout=0.2)
        try:
            rv.set_timeout(120)
            rv.compact()                              # 伸ばせば通る
            self.assertIsNone(rv.dead)
            self.assertEqual(rv.counts()["items"], 2)
        finally:
            rv.close()

    def test_N15_the_server_survives_a_client_that_walked_away(self):
        """相手が消えても、次のつながりを受けられる。"""
        gone = RemoteVault(*self.addr["vault"], timeout=0.2)
        try:
            gone.compact()
        except ConnectionError:
            pass
        gone.close()
        again = RemoteVault(*self.addr["vault"], timeout=60)
        try:
            self.assertEqual(again.counts()["items"], 2)
        finally:
            again.close()

    def test_N16_the_verb_may_have_finished_on_the_other_side(self):
        """待ち時間が切れても、向こう側では走り終わっていることがある。
        だからエラーで「まだ走っているかもしれない」と告げている。"""
        rv = RemoteVault(*self.addr["vault"], timeout=0.2)
        try:
            with self.assertRaises(ConnectionError):
                rv.compact()
        finally:
            rv.close()
        time.sleep(self.place.seconds + 0.5)
        self.assertEqual(self.place.finished, 1)      # 切れた後に走り終わっている


class TestOnlyBoxRemote(Base):
    """置き場ごとに選べる: 箱だけ通信の先、糸と語彙表は手元。"""

    SERVE = ("vault",)

    def test_N5b_mixed_placement_works(self):
        st = self.store()
        try:
            self.assertTrue(st.paths["boxes"].startswith("tcp://"))
            self.assertFalse(st.paths["linker"].startswith("tcp://"))
            self.assertFalse(st.paths["lexicon"].startswith("tcp://"))
            key = st.put(b"minato", "P1", ["tanaka"], now=T0)
            sk = st.issue_search_key("P1")
            self.assertEqual(st.search("tanaka", sk, now=T0), [key.split(":")[2]])
            self.assertEqual(st.open(key, now=T0), b"minato")
        finally:
            st.close()


class TestLexiconStaysLocal(Base):
    """語彙表だけ手元に残す(通信に載せない)構成。"""

    SERVE = ("vault", "linker")

    def test_N5c_lexicon_never_goes_on_the_wire(self):
        st = self.store()
        try:
            self.assertFalse(st.paths["lexicon"].startswith("tcp://"))
            self.assertFalse(hasattr(st.lex, "calls"))      # 往復しない=手元のまま
            key = st.put(b"minato", "P1", ["tanaka"], now=T0)
            sk = st.issue_search_key("P1")
            self.assertEqual(st.search("tanaka", sk, now=T0), [key.split(":")[2]])
            st.widen(key.split(":")[2], "P2", now=T0)
            sk2 = st.issue_search_key("P2")
            self.assertEqual(st.search("tanaka", sk2, now=T0), [])
            self.assertEqual(st.search("tanaka", sk2, now=T0 + WAIT + 1),
                             [key.split(":")[2]])            # 時間防御もそのまま
        finally:
            st.close()


class TestProtocol(unittest.TestCase):
    """1行1件のやり取りそのもの(サーバーを立てずに確かめる)。"""

    class _Fake:
        read_only = False

        def counts(self):
            return {"boxes": 1, "items": 2}

        def boom(self):
            raise ValueError("わざと失敗する")

    def test_N9_unknown_verb_is_refused_without_calling_it(self):
        out = handle_line(self._Fake(), "vault", '{"verb": "boom"}')
        self.assertIn("err", out)
        self.assertIn("その手順は無い", out)

    def test_N10_a_failing_verb_comes_back_as_an_error_not_a_crash(self):
        fake = self._Fake()
        fake.commit = fake.boom                              # 手順の名前を借りる
        out = handle_line(fake, "vault", '{"verb": "commit"}')
        self.assertIn("err", out)
        self.assertIn("ValueError", out)

    def test_N11_broken_input_does_not_take_the_server_down(self):
        for bad in ("{", "", "null", '{"verb": 1}'):
            out = handle_line(self._Fake(), "vault", bad)
            self.assertIn("err", out)


if __name__ == "__main__":
    unittest.main()
