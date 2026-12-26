"""マップ。1人分のアイテムの場所を、順番とまとまりつきで並べた、本体から切り離した写し。

マップが持つのは、場所だけ。値は入らない。誰のものか(ref)と、作った時刻、そして1行ごとに
(種類の記号, 順番, アイテムの場所token, まとまりの記号, まとまりの何番目か) だけ。
種類の名前も、まとまりの名前も、用途の名前も持たない(意味は語彙表だけが持つ)。

作ると使うを分ける:
  MapIssuer  マップを作る。対応表を全部読む、強い権限。システム側が持つ。
  MapReader  マップを使う。保管庫とマップの置き場と語彙表だけで動く。対応表は要らない(持たない)。
どちらを誰に渡すか、使う人が管理職かどうかは、NattoDBの外(会社の認証)で決める。
記録の「誰が」は、呼んだ側の自己申告。

マップは古い記録:
  - 作った後の更新は追わない。更新が要るときは、用途の糸(Natto.pull)で引く。
  - どの用途にも付いていないアイテム(撤回後の断片)も、作った時点で対応表にあれば載る。
  - 本体で消えたアイテムは、使うときに「無かった」と数える(missing)。マップ自体は残る。
  - 捨てるのは運用で決める(MapStore.dispose)。期限は持たせない。作った時刻(made_at)だけを持つ。

出口の速さ: マップを使うと、返すアイテムの数に応じて、出口の仮想時計が進む(1件ごとに per_item_sec)。
1日の上限(daily_cap)は、使ったマップの数で数える。上限を超えたら、拒否せず、翌日の0時まで待たせる。
知らないマップIDも、1件として数える(探る手段にさせない)。

守れないこと: マップと保管庫が両方盗まれると、出口を通さずに、人ごとの値が全部復元できる。
範囲外: 実時間での待ち、本人確認、マップの自動更新、期限の自動処分。
"""
import sqlite3
import secrets
import types

from . import audit
from .roles import ROLES, check_role, with_role
from .core import Lexicon
from .exit_rate import ExitRate

KIND = "kind:"    # core.Natto.kind_sym と同じ名前空間
GROUP = "group:"  # まとまりの名前は、用途名・種類名と混ざらないよう、別の接頭辞で語彙表に置く


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(buf, i):
    n = shift = 0
    while True:
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7


_HEX = frozenset("0123456789abcdef")


def _is_hex(s, n):
    return isinstance(s, str) and len(s) == n and _HEX.issuperset(s)


def _pack_str(s):
    b = s.encode("utf-8")
    return _varint(len(b)) + b


def _unpack_str(buf, i):
    n, i = _read_varint(buf, i)
    return buf[i:i + n].decode("utf-8"), i + n


def pack_entries(entries):
    """[(kind, seq, token, grp, inst), ...] を、1人分のひとかたまりのバイト列にする。
    種類・まとまりの記号が8桁の16進、トークンが16桁の16進なら、バイト列として詰める(約15バイト/件)。
    1つでも違うものがあれば、そのマップ全体を、文字列のまま(長さ+UTF-8)で持つ。どちらも元の形に戻る。"""
    groups = []
    for e in entries:
        if e[3] is not None and e[3] not in groups:
            groups.append(e[3])
    compact = all(_is_hex(e[0], 8) and _is_hex(e[2], 16) for e in entries) and all(_is_hex(g, 8) for g in groups)
    out = bytearray([1 if compact else 0])
    out += _varint(len(entries)) + _varint(len(groups))
    for g in groups:
        out += bytes.fromhex(g) if compact else _pack_str(g)
    for kind, seq, token, grp, inst in entries:
        out += bytes.fromhex(kind) if compact else _pack_str(kind)
        out += _varint(seq)
        out += bytes.fromhex(token) if compact else _pack_str(token)
        out += _varint(0 if grp is None else groups.index(grp) + 1)
        out += _varint(0 if inst is None else inst + 1)
    return bytes(out)


def unpack_entries(buf):
    compact = buf[0] == 1
    n, i = _read_varint(buf, 1)
    ng, i = _read_varint(buf, i)
    groups = []
    for _ in range(ng):
        if compact:
            groups.append(buf[i:i + 4].hex())
            i += 4
        else:
            g, i = _unpack_str(buf, i)
            groups.append(g)
    rows = []
    for _ in range(n):
        if compact:
            kind, i = buf[i:i + 4].hex(), i + 4
        else:
            kind, i = _unpack_str(buf, i)
        seq, i = _read_varint(buf, i)
        if compact:
            token, i = buf[i:i + 8].hex(), i + 8
        else:
            token, i = _unpack_str(buf, i)
        g, i = _read_varint(buf, i)
        inst, i = _read_varint(buf, i)
        rows.append((kind, seq, token, None if g == 0 else groups[g - 1], None if inst == 0 else inst - 1))
    return rows


class MapStore:
    """マップの置き場。保管庫・対応表とは、別のファイル(別の保管先)に置く。
    1つのマップは、1行(map_id, ref, 作った時刻, 中身のバイト列)。中身は pack_entries の形式。"""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA secure_delete=ON")  # 捨てたマップの中身を、ファイルの中でも塗りつぶす
        self.db.execute(
            # 行番号つきの表にする: 主キー順の表(WITHOUT ROWID)は、1行が約1KBを超えると中身をページの外へ
            # はみ出させ、そのたびに4KBのページを丸ごと使う(100人で、本体の約3倍の大きさになった)。
            "CREATE TABLE IF NOT EXISTS maps("
            "rid INTEGER PRIMARY KEY, map_id TEXT UNIQUE, ref TEXT, made_at REAL, body BLOB)")

    def add(self, ref, made_at, entries):
        """entries: [(kind, seq, token, grp, inst), ...] を、この順番で。map_id を返す。"""
        map_id = "mp-" + secrets.token_hex(8)
        self.db.execute("INSERT INTO maps(map_id, ref, made_at, body) VALUES(?,?,?,?)", (map_id, ref, made_at, pack_entries(entries)))
        self.db.commit()
        return map_id

    def get(self, map_id):
        """(ref, made_at, [(kind, seq, token, grp, inst), ...]) または None。"""
        m = self.db.execute("SELECT ref, made_at, body FROM maps WHERE map_id=?", (map_id,)).fetchone()
        if m is None:
            return None
        return m[0], m[1], unpack_entries(m[2])

    def ids(self, ref=None):
        """[(map_id, made_at), ...]。作った順。ref を渡すと、その人のマップだけ。"""
        if ref is None:
            q = self.db.execute("SELECT map_id, made_at FROM maps ORDER BY made_at, map_id")
        else:
            q = self.db.execute(
                "SELECT map_id, made_at FROM maps WHERE ref=? ORDER BY made_at, map_id", (ref,))
        return q.fetchall()

    def dispose(self, map_id):
        """マップを捨てる。捨てたら True。無ければ False。(ファイルシステムの控えまでは消せない)"""
        n = self.db.execute("DELETE FROM maps WHERE map_id=?", (map_id,)).rowcount
        self.db.commit()
        return n > 0

    def close(self):
        self.db.commit()
        self.db.close()


class MapIssuer:
    """マップを作る側。対応表を全部読むので、強い権限。使う管理職とは別の人・別の経路に置く。"""

    def __init__(self, natto, store, groups=None, audit_path=None, roles=ROLES):
        """groups: {まとまりの名前: [種類の名前, ...]}。並べた順が、マップの中のまとまりと種類の順番になる。
        1つの種類は、1つのまとまりにだけ入れる。"""
        self.n = natto
        self.store = store
        self.groups = {g: list(ks) for g, ks in (groups or {}).items()}
        self._of = {}
        for g, ks in self.groups.items():
            for k in ks:
                if k in self._of:
                    raise ValueError(f"種類 {k!r} が、2つのまとまり({self._of[k]!r}, {g!r})に入っている")
                self._of[k] = g
        self.audit_path = audit_path
        self.roles = roles          # 記録に使う区分の語彙(運用主体が決める。None なら検証しない)
        self.prev = audit.last_hash(audit_path) if audit_path else audit.ZERO

    def _log(self, ev):
        if self.audit_path:
            self.prev = audit.append(self.audit_path, self.prev, ev)

    def make(self, ref, who=None, now=None, role=None):
        """その人のアイテムの場所を全部(断片も含めて)並べて、マップを作る。map_id を返す。
        アイテムが1つも無い人は KeyError。時刻は、核に時計がつながっていれば時計から、無ければ now を渡す。"""
        check_role(role, self.roles)
        now = self.n._now(now)
        rows = list(self.n.linker.rows(ref))
        if not rows:
            self._log(with_role({"t": round(float(now), 3), "op": "MAPMAKE", "purpose": "map:make",
                                 "who": who, "n": 0, "ok": False}, role))
            raise KeyError("そのIDには、アイテムが無い")
        gorder = {g: i for i, g in enumerate(self.groups)}
        items = []
        for idx, (ksym, seq, token, _anchors) in enumerate(rows):
            kname = self.n.kind_name(ksym)
            g = self._of.get(kname)
            if g is None:
                key = (len(gorder), 0, 0, idx)                       # まとまりの無いものは、最後に、元の順で
                grp, inst = None, seq
            else:
                key = (gorder[g], seq, self.groups[g].index(kname), idx)  # まとまり → 何番目 → 種類の順
                grp, inst = self.n.lex.symbol(GROUP + g, create=True), seq
            items.append((key, (ksym, seq, token, grp, inst)))
        items.sort(key=lambda x: x[0])
        entries = [e for _, e in items]
        map_id = self.store.add(ref, float(now), entries)
        self._log(with_role({"t": round(float(now), 3), "op": "MAPMAKE", "purpose": "map:make",
                             "who": who, "n": len(entries), "ok": True, "map": map_id}, role))
        return map_id


class MapResult:
    """マップを使った結果。groups: {まとまりの名前: [ {種類: 値}, ... ]}(何番目かの順)、
    singles: {種類: [値, ...]}(まとまりの無いもの)、missing: 本体に無かった件数、ready_at: 出口の時計。"""

    def __init__(self, ref, made_at, groups, singles, missing, ready_at):
        self.ref, self.made_at = ref, made_at
        self.groups, self.singles = groups, singles
        self.missing, self.ready_at = missing, ready_at

    @property
    def n(self):
        return sum(len(v) for v in self.singles.values()) + sum(
            len(inst) for g in self.groups.values() for inst in g)


class _Shim:
    """ExitRate が見る、最小の形(核の時計と、大きなデータの種類だけ)。対応表は持たない。"""

    def __init__(self, clock, blob_kinds):
        self.n = types.SimpleNamespace(clock=clock, blob_kinds=set(blob_kinds))


class MapReader:
    """マップを使う側。保管庫・マップの置き場・語彙表だけで動く。対応表は、持たないし、読まない。"""

    def __init__(self, vault, store, lex, blobs=None, blob_kinds=(), start=0.0,
                 per_item_sec=0.2, daily_cap=None, bytes_per_sec=None, audit_path=None, clock=None,
                 roles=ROLES):
        self.vault, self.store, self.lex = vault, store, lex
        self.blobs, self.blob_kinds = blobs, set(blob_kinds)
        self.roles = roles          # 記録に使う区分の語彙(運用主体が決める。None なら検証しない)
        self.exit = ExitRate(_Shim(clock, self.blob_kinds), start, per_record_sec=per_item_sec,
                             daily_cap=daily_cap, audit_path=audit_path,
                             bytes_per_sec=bytes_per_sec, roles=roles)

    def sync(self, to_clock=None):
        return self.exit.sync(to_clock)

    def _charge(self, n_items):
        """1件(使ったマップ1つ)として上限に数え、返すアイテムの数に応じて、時計を進める。"""
        ex = self.exit
        ex._charge()
        extra = ex.per * max(n_items - 1, 0)
        if extra:
            ex.clock += extra
            d = int(ex.clock // 86400)
            if d > ex.day:
                ex.day, ex.used_today = d, 1

    def use(self, map_id, who=None, role=None):
        """マップの通りに、保管庫から値を集めて、1人分を組み立てる。MapResult を返す。
        知らない map_id は KeyError(1件として数え、記録に ok=False で残す)。"""
        check_role(role, self.roles)
        got = self.store.get(map_id)
        self._charge(len(got[2]) if got else 1)
        if got is None:
            self.exit._log(with_role({"t": round(self.exit.clock, 3), "op": "MAPUSE", "purpose": "map:use",
                                      "who": who, "n": 0, "ok": False, "map": map_id}, role))
            raise KeyError("そのマップは無い")
        ref, made_at, entries = got
        names = {v: k for k, v in Lexicon(self.lex.path).map.items()}  # 記号 -> 名前(使うたびに読み直す)
        blob_syms = {s for s, nm in names.items() if nm.startswith(KIND) and nm[len(KIND):] in self.blob_kinds}
        groups, singles, flat, missing = {}, {}, {}, 0
        for ksym, _seq, token, gsym, inst in entries:
            hit = self.vault.get(token)
            if hit is None:
                missing += 1
                continue
            value = hit[0]
            if ksym in blob_syms:
                try:
                    value = self.blobs.get(value)
                except FileNotFoundError:
                    missing += 1
                    continue
            kname = names.get(ksym, "")[len(KIND):]
            flat.setdefault(kname, []).append(value)
            if gsym is None:
                singles.setdefault(kname, []).append(value)
            else:
                gname = names.get(gsym, "")[len(GROUP):]
                groups.setdefault(gname, {}).setdefault(inst, {})[kname] = value
        groups = {g: [d[i] for i in sorted(d)] for g, d in groups.items()}
        ready_at = self.exit._charge_bytes(flat)
        res = MapResult(ref, made_at, groups, singles, missing, ready_at)
        self.exit._log(with_role({"t": round(self.exit.clock, 3), "op": "MAPUSE", "purpose": "map:use",
                                  "who": who, "n": res.n, "ok": True, "map": map_id}, role))
        return res
