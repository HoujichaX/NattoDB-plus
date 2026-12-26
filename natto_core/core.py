"""NattoDB 核。アイテム・リンク・アンカー・テンプレート・用途で引く。それだけ。

入れていないもの: 取り込み、送付、ゴミ箱、掃除、バックアップ、出口の速度、
数値のずらし、辞書。これらは外の部品で、核ができてから足す。

三つの置き場:
  保管庫 Vault   アイテムの値とアンカーだけ。誰のアイテムか、何の種類かを知らない。
  対応表 Linker  誰の、どの種類のアイテムかと、そのアイテムの場所(token)。リンクの側のアンカーを持つ。
  語彙表 Lexicon 用途名とアンカー記号の対応。保管庫と対応表には記号しか無い。

置き場は、別々の場所に置き分けられる(Natto(vault_path=..., linker_path=...,
lexicon_path=...)。大きなデータを使うなら blobs_path も)。root を渡せば、その下に並べる
手軽な置き方になる。奪われてはいけないのは、断片そのものより、それを束ね直す対応表の側。

アンカーは (記号, 有効になる時刻) の組。外すのは即時、付け足しは待ち(時間防御)。
アイテムの側とリンクの側の両方に同じ記号が有効で付いているときだけ、結ばれる。
"""
import json
import os
import secrets
import sqlite3

from .blob import BlobStore

WAIT = 7 * 86400  # 付け足しが効くまでの待ち(秒)。時刻は呼ぶ側が渡す(仮想時計)。


def _active(anchors, sym, now):
    return any(s == sym and t <= now for s, t in anchors)


class Lexicon:
    """用途名 <-> アンカー記号。意味を持つのはこの表だけ。

    read_only=True で開くと、書き足しも保存もできない(渡された側が構造上書けない、
    という形を作るため。権限の確認ではなく、書く手段を持たせない)。
    """

    def __init__(self, path, read_only=False):
        self.path = path
        self.read_only = read_only
        self.map = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.map = json.load(f)

    def symbol(self, purpose, create=False):
        if purpose not in self.map:
            if not create:
                return None
            if self.read_only:
                raise PermissionError("読み取り専用の語彙表には書き足せない")
            self.map[purpose] = secrets.token_hex(4)
            self._save()
        return self.map[purpose]

    def names(self, prefix=None, exclude_prefix=None):
        """登録されている名前を返す。prefix で絞り、exclude_prefix で除く。

        呼ぶ側が self.map を直接走査せずに済むようにするための手順。
        語彙表を通信の先に置けるようにするには、内側を直接触らせないことが要る。
        """
        out = [n for n in self.map
               if (prefix is None or n.startswith(prefix))
               and (exclude_prefix is None or not n.startswith(exclude_prefix))]
        return sorted(out)

    def rename(self, old_name, new_name) -> None:
        """名前だけ付け替える(記号は変えない)。呼ぶ側が重複を確かめてから呼ぶこと。"""
        if self.read_only:
            raise PermissionError("読み取り専用の語彙表は付け替えられない")
        if old_name not in self.map:
            raise ValueError(f"登録されていない名前: {old_name}")
        self.map[new_name] = self.map.pop(old_name)
        self._save()

    def name(self, sym):
        for k, v in self.map.items():
            if v == sym:
                return k
        return None

    def _save(self):
        if self.read_only:
            raise PermissionError("読み取り専用の語彙表は保存できない")
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.map, f, ensure_ascii=False)
        os.replace(tmp, self.path)


class Template:
    """アイテムの種類 -> そのアイテムに付ける用途名の一覧。取り込む時点で付ける。同意の範囲そのもの。"""

    def __init__(self, kinds):
        self.kinds = {k: list(v) for k, v in kinds.items()}


class Vault:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA secure_delete=ON")  # 消した行の中身を、ファイルの中でも塗りつぶす
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS items("
            "token TEXT PRIMARY KEY, value TEXT, anchors TEXT) WITHOUT ROWID")

    def put(self, value, anchors):
        token = secrets.token_hex(8)
        self.db.execute("INSERT INTO items VALUES(?,?,?)",
                        (token, value, json.dumps(anchors)))
        return token

    def get(self, token):
        r = self.db.execute("SELECT value, anchors FROM items WHERE token=?",
                            (token,)).fetchone()
        return None if r is None else (r[0], [tuple(a) for a in json.loads(r[1])])

    def set_anchors(self, token, anchors):
        self.db.execute("UPDATE items SET anchors=? WHERE token=?",
                        (json.dumps(anchors), token))

    def delete(self, token):
        self.db.execute("DELETE FROM items WHERE token=?", (token,))

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()


class Linker:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS links("
            "ref TEXT, kind TEXT, seq INTEGER, token TEXT, anchors TEXT,"
            "PRIMARY KEY(ref, kind, seq)) WITHOUT ROWID")

    def next_seq(self, ref, kind):
        r = self.db.execute("SELECT MAX(seq) FROM links WHERE ref=? AND kind=?",
                            (ref, kind)).fetchone()[0]
        return 0 if r is None else r + 1

    def add(self, ref, kind, token, anchors):
        self.db.execute("INSERT INTO links VALUES(?,?,?,?,?)",
                        (ref, kind, self.next_seq(ref, kind), token, json.dumps(anchors)))

    def rows(self, ref):
        for kind, seq, token, a in self.db.execute(
                "SELECT kind, seq, token, anchors FROM links WHERE ref=? ORDER BY kind, seq",
                (ref,)):
            yield kind, seq, token, [tuple(x) for x in json.loads(a)]

    def set_anchors(self, ref, kind, seq, anchors):
        self.db.execute("UPDATE links SET anchors=? WHERE ref=? AND kind=? AND seq=?",
                        (json.dumps(anchors), ref, kind, seq))

    def delete(self, ref, kind, seq):
        self.db.execute("DELETE FROM links WHERE ref=? AND kind=? AND seq=?", (ref, kind, seq))

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()


class Natto:
    def __init__(self, root=None, wait=WAIT, blob_kinds=(), clock=None,
                 vault_path=None, linker_path=None, lexicon_path=None, blobs_path=None):
        """root を渡すと、その下に置き場を並べる(手軽な既定の置き方)。

        置き場を別々の場所に置き分けたい時は、vault_path・linker_path・lexicon_path
        (大きなデータを使うなら blobs_path も)を個別に渡す。root と混ぜてもよく、
        渡したものが優先される。別のディレクトリ、別のマウント、別のディスクに分けられる。
        実際にどこへ置いたかは self.paths で確認できる。

        注: sqlite はローカルのファイルシステムを前提にしている。ネットワーク越しの共有
        (NFS など)に置いた場合の施錠(ロック)の挙動には既知の問題があり、試していない。
        「置き場ごとに別のサーバー」を本当にやるなら、各置き場をそれぞれの処理の後ろに
        入れて、その間を通信にする——という作りそのものの変更になる。
        """
        def place(explicit, name):
            if explicit is not None:
                return explicit
            if root is None:
                raise ValueError(
                    "root を渡すか、置き場(vault_path・linker_path・lexicon_path、"
                    "大きなデータを使うなら blobs_path も)を全部指定すること")
            return os.path.join(root, name)

        self.wait = wait
        self.clock = clock  # 時計(clocks.ClockSet など、read() を持つもの)。つなげば時刻は時計から決まる。なければ、呼ぶ側が渡す
        self.blob_kinds = set(blob_kinds)  # 値が大きなデータ(bytes)の種類。別の置き場に丸ごと置く
        self.paths = {"vault": place(vault_path, "vault.db"),
                      "linker": place(linker_path, "linker.db"),
                      "lexicon": place(lexicon_path, "lexicon.json")}
        if self.blob_kinds:
            self.paths["blobs"] = place(blobs_path, "blobs")
        for key, p in self.paths.items():
            # blobs はそれ自体がディレクトリ(BlobStore が自分で作る)。他はファイル。
            if key != "blobs":
                os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
        self.blobs = BlobStore(self.paths["blobs"]) if self.blob_kinds else None
        self.vault = Vault(self.paths["vault"])
        self.linker = Linker(self.paths["linker"])
        self.lex = Lexicon(self.paths["lexicon"])

    def close(self):
        self.vault.close()
        self.linker.close()

    def _now(self, now):
        """核の「今」。時計がつながっていれば、時計から。呼ぶ側は時刻を渡せない(渡すと ValueError)。
        つながっていなければ、呼ぶ側が渡す(渡さなければ ValueError)。"""
        if self.clock is None:
            if now is None:
                raise ValueError("時刻を渡すか、時計をつなぐ")
            return now
        if now is not None:
            raise ValueError("時計をつないだ核では、時刻を渡せない")
        return self.clock.read()

    # アイテムの種類も記号で持つ。用途名と混ざらないよう接頭辞で名前空間を分ける。
    def kind_sym(self, kind, create=False):
        return self.lex.symbol("kind:" + kind, create=create)

    def kind_name(self, sym):
        n = self.lex.name(sym)
        return None if n is None else n[len("kind:"):]

    # --- 取り込み(分解済みのアイテムを受け取る。分解そのものは外の部品) ---
    def put(self, ref, items, template, now=None):
        """items: {種類: 値 または 値のリスト}。テンプレートに無い種類は拒否。"""
        for kind in items:
            if kind not in template.kinds:
                raise KeyError(f"テンプレートに無い種類: {kind}")
        now = self._now(now)
        for kind, vals in items.items():
            if not isinstance(vals, list):
                vals = [vals]
            anchors = [(self.lex.symbol(p, create=True), now) for p in template.kinds[kind]]
            ksym = self.kind_sym(kind, create=True)
            for v in vals:
                if kind in self.blob_kinds:
                    v = self.blobs.put(v)  # 保管庫のアイテムには、置き場のファイル名だけを入れる
                token = self.vault.put(v, anchors)
                self.linker.add(ref, ksym, token, anchors)
        self.vault.commit()
        self.linker.commit()

    # --- 用途で引く ---
    def pull(self, ref, purpose, now=None):
        now = self._now(now)
        sym = self.lex.symbol(purpose)
        out = {}
        if sym is None:
            return out
        for kind, seq, token, la in self.linker.rows(ref):
            if not _active(la, sym, now):
                continue
            got = self.vault.get(token)
            if got is None:
                continue
            value, va = got
            if not _active(va, sym, now):  # アイテムの側にも同じ記号が要る
                continue
            kname = self.kind_name(kind)
            if kname in self.blob_kinds:
                value = self.blobs.get(value)
            out.setdefault(kname, []).append(value)
        return out

    # --- 外す(即時・両側) ---
    def narrow(self, ref, kind, purpose):
        sym = self.lex.symbol(purpose)
        if sym is None:
            return
        ks = self.kind_sym(kind)
        for k, seq, token, la in list(self.linker.rows(ref)):
            if k != ks:
                continue
            self.linker.set_anchors(ref, k, seq, [a for a in la if a[0] != sym])
            got = self.vault.get(token)
            if got:
                self.vault.set_anchors(token, [a for a in got[1] if a[0] != sym])
        self.vault.commit()
        self.linker.commit()

    def revoke(self, ref, purpose, erase=False):
        """同意の取り消し: その人の全てのアイテムから、その用途のアンカーを外す。
        他の用途にも付いているアイテムは残る。その用途だけで使っていたアイテムは、アンカーが無くなって断片になる。
        erase=False(既定): 断片は残す。消すのは sweep(お掃除)のとき。 erase=True: その場でその人の断片を消す。"""
        kinds = {self.kind_name(k) for k, _, _, _ in self.linker.rows(ref)}
        for k in kinds:
            self.narrow(ref, k, purpose)
        return self.sweep(ref) if erase else 0

    def sweep(self, ref=None, limit=None):
        """お掃除: 断片(片側でもアンカーが1つも無いアイテム)を消す。保管庫のアイテム、対応表の行、置き場のファイル。
        ref を渡すとその人だけ、渡さなければ全員。limit を渡すと、その件数まで。消した件数を返す。
        付け足し待ちのアンカー(まだ効いていないもの)が付いているアイテムは、断片ではない。"""
        refs = [ref] if ref is not None else [
            r for (r,) in self.linker.db.execute("SELECT DISTINCT ref FROM links ORDER BY ref").fetchall()]
        n = 0
        for r in refs:
            for k, seq, token, la in list(self.linker.rows(r)):
                if limit is not None and n >= limit:
                    break
                got = self.vault.get(token)
                if la and got and got[1]:
                    continue
                if got and self.kind_name(k) in self.blob_kinds:
                    self.blobs.delete(got[0])
                self.vault.delete(token)
                self.linker.delete(r, k, seq)
                n += 1
        self.vault.commit()
        self.linker.commit()
        return n

    # --- 付け足す(待ちがかかる) ---
    def widen(self, ref, kind, purpose, now=None, side="both"):
        sym = self.lex.symbol(purpose, create=True)
        due = self._now(now) + self.wait
        ks = self.kind_sym(kind)
        for k, seq, token, la in list(self.linker.rows(ref)):
            if k != ks:
                continue
            if side in ("both", "linker") and not any(a[0] == sym for a in la):
                self.linker.set_anchors(ref, k, seq, la + [(sym, due)])
            got = self.vault.get(token)
            if got and side in ("both", "vault") and not any(a[0] == sym for a in got[1]):
                self.vault.set_anchors(token, got[1] + [(sym, due)])
        self.vault.commit()
        self.linker.commit()
