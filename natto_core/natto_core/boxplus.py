"""NattoDB+ の試作(箱方式・分離やり直し版): 断片を固定サイズの箱の区画に詰める。

本体(core.py)の「三つの置き場」に揃えて、ファイルを分ける。前の版は、箱・糸・名前を
全部1つのsqliteファイルに入れていたため、鍵を一切使わない生SQLだけで断片を束ね直せて
しまっていた(意味の断絶が、同じファイルの中で元に戻る)。奪われてはいけないのは糸。

三つの置き場:
  箱の保管庫 BoxVault   箱(固定サイズ)の区画に断片を詰める。アイテムの値とアンカー
                        だけ。どのキーワードのアイテムかを知らない。      boxes.db
                        区画の大きさはこのファイル自身(meta表)が持つ。
                        整理だけなら BoxMaintenance で、このファイルだけを開けばよい
                        (糸も語彙表もmaster_keyも要らない)。箱と糸の食い違いを探すのは
                        BoxReconcile(報告するだけで、直さない)。
  対応表 BoxLinker      どのキーワードのアイテムかと、その場所(item_id)。リンクの側の
                        アンカーを持つ。これが「糸」。                    linker.db
  語彙表 Lexicon        用途名と記号の対応(core.py の Lexicon をそのまま使う)。
                        キーワードもここに kw: 付きで入る(下記「鍵は保険」の最後を
                        参照。取り込み側から秘密を外した代償)。          lexicon.json

アンカーは (記号, 有効になる時刻) の組。外すのは即時、付け足しは待ち(時間防御)。
アイテムの側とリンクの側の両方に同じ記号が有効で付いているときだけ、結ばれる
(search で糸の側を、open でアイテムの側を確かめる)。
外す側(BoxConsent)と付け足す側(BoxGrant)は、窓口を分けてある。鍵を持たない窓口で
付け足せると、別の用途の読み手に断片を渡せてしまうため(BoxGrant を参照)。
箱の側のアンカーは、そのまま置くか目隠しするかを anchor_placement で選ぶ。

鍵は保険(守りの本体は分離であって、鍵ではない):
  master_key  読み出し側だけが持つ。データのファイルには一切保存しない
              (generate_master_key() で作り、ファイルとは別の場所で保管する想定)。
  探索カギ    目的ラベルごとに1つ。BoxKeyIssuer が発行する。これが無いと、その目的の
  search_key  アイテムは検索結果にすら出てこない(件数も見えない)。
  開封カギ    アイテムごとに個別。**読み出し側だけが発行できる**
  open_key    (BoxReader.issue_open_key)。探索カギだけでは中身は読めない。

  取り込み側は秘密を一切持たない(anchor_placement="plain" のとき): BoxWriter は
  master_key を受け取らず(属性ごと持たない)、返すのは item_id だけで、開封カギを
  作れない。「読み出しの資格を発行できる人」と「書き込む人」を構造として分けるため
  ——発行できる側に持ち出し用の媒体を置くと、その媒体を盗まれた時点で読まれてしまうので
  (署名と検証を分けても、発行者が持ち出し側にいる限り同じ)。
  anchor_placement="blind" を選んだ場合だけは、箱の側のアンカーを item ごとに目隠しする
  ために鍵が要るので、この性質は手放すことになる。

  正直に書く: API経由の鍵は、ファイルを直接読まれる攻撃そのものは止められない(生SQLは
  鍵を通らない)。そこを守る担当は分離の側。
  また、取り込み側から秘密を外した代償として、**キーワードの平文が語彙表に戻った**。
  以前はキーワード記号を HMAC(master_key, キーワード) で計算していたので、linker.db と
  lexicon.json が両方漏れても「どのキーワードの行か」は分からなかった。今は語彙表を
  引けば分かる。この保険を別の形で取り戻す道は、まだ検討していない。

箱の仕組み:
  - 箱1個の中に小さい区画を複数並べ、そこに断片を詰める(断片が小さい時の無駄を減らす
    ため。bench_boxplus.py の実測による)。区画の大きさと1箱あたりの区画数は、扱う断片
    の典型的な大きさに合わせて、構築する一番最初に決める。**既定値は置いていない**
    (架空データで決めた数字が、根拠のないまま使われてしまうため)。実際に入れる断片を
    measure_fragments() / size_for() に渡すと、何を指定すればよいかが出る。
  - 空の箱・区画の余白はランダムなバイト列で埋める(使用中と未使用を外見で区別させない
    ため)。消す時もランダムなバイト列で上書きする。
  - 詰める場所はランダムに選ぶ。shuffle() で箱の物理位置を並べ替え、compact() でスカスカ
    な箱同士をまとめ直す(どちらも孤児掃除のような低頻度処理に相乗りさせる想定)。

引き継がなかったもの:
  - saltの書き換え履歴の鎖(salt_log)。「糸が断片と同じファイルにある」前提の上に
    乗っていたもので、引き継がない。
    (master_keyの入れ替えは rekey() として作り直した。BoxStore.rekey を参照。)
  - 時計(clocks)の接続。時刻は呼ぶ側が渡す。

まだ解決していないこと(正直に書く):
  - ファイルを分けた以上、保管庫と対応表は別々のトランザクションになる。片方だけ書き
    終わった状態がありうる(本体の core.py も vault.commit()/linker.commit() と同じ性質)。
    これは無くせない(一つにまとめるには両方を1接続で ATTACH する必要があり、置き場を
    分けた設計に反する)ので、代わりに次の二つで扱っている:
      1. commit の順序を、安全な向きに固定した。保管庫を先に確定させるので、どの半端な
         状態でも読み出しは item の側で止まる——中身が意図より見えることはなく、同意の
         撤回(即時であるべき方)は途中で落ちても効く。測定済み。
      2. 取り込みの途中で落ちたことが後から判るよう、箱に pending(糸を何行書く予定か)
         を残す。キーワードの記号は持たせない——記号を箱に置くと、箱だけを盗んだ側に糸を
         渡すことになるため。成功したら消すので平常時は空で、ファイルも増えない。
         代わりに put が commit 1回ぶん重くなる(+0.59ms/件、+47.7%)。記録するかどうかは
         record_intent で選べる。なお compact() は最後に一度だけ commit するので、途中で
         落ちれば全部巻き戻る(測定済み)。
    残った半端な状態は BoxReconcile が見つける。直さない——keywords なしの断片も、
    widen(side="item") の片側アンカーも正当に作れるので、どれが事故かは判らないため。
  - 箱の保管庫を単体で見ると、アンカー(用途記号)で断片を束ねることはできる。本体の
    Vault がアンカーを持っているのに揃えた既定("plain")の性質。漏れるのは「用途が
    いくつあるか・それぞれ何件か・どの断片が同じ用途か」まで(実測)。これを嫌うなら
    anchor_placement="blind" を選べるが、取り込みと撤回に鍵が要るようになる。
  - アイテムごとの管理情報のオーバーヘッドは、まだ素朴な保存より大きい(bench_boxplus.py)。
  - 介入ルートの窓口(BoxWriter・BoxReader など)は、手順の層では分かれているが、
    同じプロセスの中では突き抜けられる。窓口は置き場そのもの(BoxVault など)を持って
    いて、置き場の側には書き込みの手順がある——BoxReader を渡された側も
    reader.vault.put(...) を呼べば書けてしまう(実際に確認済み)。窓口の分割で得られる
    のは「その介入の手順を持たせない」ところまでで、本当に書けなくするには、
    別のプロセスに分けて、置き場に手が届かないようにするしかない。
  - 三つの置き場は、boxes_path・linker_path・lexicon_path で別々の場所に置き分けられる
    (別のディレクトリ、別のマウント、別のディスク)。ただし sqlite は、もともとローカル
    のファイルシステムを前提にしている。ネットワーク越しの共有(NFS など)に置いた場合の
    施錠(ロック)の挙動には既知の問題があり、ここでは試していない。「置き場ごとに別の
    サーバー」を本当にやるなら、各置き場をそれぞれの処理(プロセス)の後ろに入れて、
    その間を通信にする——という、作りそのものの変更になる。そこには手を付けていない。
"""
import hashlib
import hmac
import json
import os
import random
import secrets
import sqlite3

from .core import WAIT, Lexicon, _active

# データベースを作る時に指定しなければ使う、仮の既定値。
MAX_SUB_SLOT_SIZE = 256    # 先頭1バイトで長さを表すので、値は255バイトまで

# 区画の大きさに既定値は置かない。架空データで決めた数字を既定にすると、それが
# 根拠のないまま使われてしまうため。新しく作るときは必ず指定する(開き直すときは、
# ファイル自身が覚えているので要らない)。何を指定すればよいかは、実際に入れる断片を
# measure_fragments() / size_for() に渡して測る。


def measure_fragments(fragments):
    """断片の大きさを測って、区画の大きさを決めるための材料を返す(決めはしない)。

    fragments: 断片(bytes)の並び。
    返すもの: 件数・最小・中央・平均・最大・パーセンタイルと、区画の大きさごとの
              「入らない断片の数」「1件あたりの余白」の表。

    余白は無駄ではない: どの断片も同じバイト数を占めるので、ファイル上では3バイトの値と
    27バイトの値が見分けられない(断片の長さを隠す防御)。大きくするほど、その分を払う。
    """
    sizes = sorted(len(f) for f in fragments)
    if not sizes:
        raise ValueError("断片が1つも渡されていない")
    n = len(sizes)

    def pct(q):
        return sizes[min(int(n * q / 100), n - 1)]

    table = []
    for slot in sorted({4, 8, 12, 16, 20, 24, 32, 48, 64, sizes[-1] + 1}):
        if slot > MAX_SUB_SLOT_SIZE:
            continue
        fits = [v for v in sizes if v <= slot - 1]
        over = n - len(fits)
        table.append({
            "sub_slot_size": slot,
            "rejected": over,
            "rejected_pct": over / n * 100,
            "waste_per_item": (sum(slot - 1 - v for v in fits) / len(fits)) if fits else None,
        })
    return {
        "count": n, "min": sizes[0], "median": pct(50),
        "mean": sum(sizes) / n, "max": sizes[-1],
        "percentiles": {q: pct(q) for q in (50, 90, 95, 99)},
        "table": table,
    }


def size_for(fragments, drop_pct=0.0) -> int:
    """「何パーセントまで捨ててよいか」を決めると、それに足りる一番小さい区画の大きさを返す。

    drop_pct=0 なら、渡した断片が全部入る大きさ。捨てるぶんは、割り方の規則で
    さらに細かく割るか、入れないかを、使う側が決めることになる。
    """
    if not 0 <= drop_pct < 100:
        raise ValueError(f"drop_pct は 0以上100未満: {drop_pct}")
    sizes = sorted(len(f) for f in fragments)
    if not sizes:
        raise ValueError("断片が1つも渡されていない")
    keep = len(sizes) - int(len(sizes) * drop_pct / 100)
    slot = sizes[min(keep, len(sizes)) - 1] + 1
    if slot > MAX_SUB_SLOT_SIZE:
        raise ValueError(
            f"必要な区画 {slot} が上限 {MAX_SUB_SLOT_SIZE} を超える"
            f"(長い断片を、割り方の規則でさらに細かく割る必要がある)")
    return slot

ID_SIZE = 6            # box_id・item_idの大きさ(バイト)。
MASTER_KEY_SIZE = 32   # generate_master_key() が作るマスター鍵の大きさ(バイト)。
TOKEN_SIZE = 16        # HMAC-SHA256の出力(32バイト)を、ここまで切り詰めて使う。
SALT_SIZE = 8          # カギの作り直しに使う、小さな乱数の大きさ(バイト)。
KW_PREFIX = "kw:"      # 語彙表の名前空間(キーワードと用途名が混ざらないように)。


def generate_master_key() -> bytes:
    """マスター鍵を作る。データのファイルとは別の場所で保管すること。"""
    return secrets.token_bytes(MASTER_KEY_SIZE)


class BoxVault:
    """箱の保管庫: 断片とアンカーだけ。どのキーワードのアイテムかを知らない。"""

    def __init__(self, path, sub_slot_size=None, sub_slots_per_box=None, read_only=False,
                 record_intent=None, anchor_placement=None, shared=False):
        """区画の大きさは、このファイルを最初に作る時に決めて、ファイルの中(meta表)に
        書いておく。2回目以降に開く時は、ファイルに書かれている値を使う(渡さなくてよい)。
        違う値を渡されたら、黙って従わずにエラーにする——区画の大きさが食い違ったまま
        compact() などを動かすと、中身が静かに壊れるか、途中で落ちるため。

        read_only=True で開くと、sqlite 自体が書き込みを拒む。渡された側は、窓口を
        突き抜けて vault.put(...) を呼んでも書けない(権限の確認ではなく、書く手段が無い)。
        既に在るファイルにしか使えない。"""
        self.read_only = read_only
        # shared=True は「複数のつながりから使う」指定。sqlite の接続はスレッドに
        # 縛られているので、通信の先に置くときはこれが要る(PlaceServer が順番に通す)。
        if read_only:
            self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                      check_same_thread=not shared)
        else:
            self.db = sqlite3.connect(path, check_same_thread=not shared)
            self.db.execute("PRAGMA secure_delete=ON")  # 消した行の中身を、ファイルの中でも塗りつぶす
            self.db.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS boxes("
                "box_id BLOB PRIMARY KEY, slot INTEGER, occupied_mask INTEGER, payload BLOB)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS items("
                "item_id BLOB PRIMARY KEY, box_id BLOB, sub_slot INTEGER,"
                "anchors TEXT, open_salt BLOB)")
            # 取り込みの途中で落ちたことを、後から判る形にする(置き場をまたぐ書き込みは
            # 一つにまとまらないため)。糸を何行書く予定かだけを持ち、キーワードの記号は
            # 持たない——記号を箱に置くと、箱だけを盗んだ側に糸を渡すことになる。
            # 成功したら消すので、平常時は空。残っているのは「落ちた分」だけ。
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS pending(item_id BLOB PRIMARY KEY, owed INTEGER)")
            # items は item_id で引く作りなので、box_id からは引けない。compact が
            # 1回の移動ごとに「この箱のこの区画は、どの断片か」を聞くのに、断片の表を
            # 全部読んでいた(2万件で のべ2億3千万行。実測で確認)。
            # この索引は item_id → box_id の対応から作られるもので、ファイルに既に
            # 入っている以上のことは何も足さない(盗んだ側が得るものは変わらない)。
            self.db.execute("CREATE INDEX IF NOT EXISTS items_by_box "
                            "ON items(box_id, sub_slot)")

        raw_meta = {k: v for k, v in self.db.execute("SELECT k, v FROM meta")}
        placement_stored = raw_meta.pop("anchor_placement", None)
        self.key_check = raw_meta.pop("key_check", None)
        stored = {k: int(v) for k, v in raw_meta.items()}
        if stored:
            for name, asked in (("sub_slot_size", sub_slot_size),
                                ("sub_slots_per_box", sub_slots_per_box)):
                if asked is not None and asked != stored[name]:
                    raise ValueError(
                        f"この箱のファイルは {name}={stored[name]} で作られている"
                        f"(渡された値: {asked})")
            self.sub_slot_size = stored["sub_slot_size"]
            self.sub_slots_per_box = stored["sub_slots_per_box"]
        elif read_only:
            raise ValueError("読み取り専用で開けるのは、既に作られている箱のファイルだけ")
        else:
            if sub_slot_size is None or sub_slots_per_box is None:
                raise ValueError(
                    "新しく作るときは sub_slot_size と sub_slots_per_box を必ず指定する"
                    "(既定値は置いていない)。実際に入れる断片を measure_fragments() か "
                    "size_for() に渡すと、何を指定すればよいかが出る。")
            self.sub_slot_size = sub_slot_size
            self.sub_slots_per_box = sub_slots_per_box
            self.db.executemany(
                "INSERT INTO meta VALUES(?,?)",
                [("sub_slot_size", str(self.sub_slot_size)),
                 ("sub_slots_per_box", str(self.sub_slots_per_box))])

        # 箱の側のアンカーを、そのまま置くか目隠しするか。データの形が変わるので、
        # 食い違いはエラーにする(区画の大きさと同じ扱い)。
        #   "plain" (既定) 用途記号をそのまま置く。本体の Vault に揃えた形。箱だけを
        #                  盗まれると、用途ごとの塊に分けられる(件数までは判る)。
        #   "blind"        HMAC(master_key, item_id‖記号) を置く。item ごとに見た目が
        #                  変わるので、箱だけでは塊に戻せない。代わりに master_key が
        #                  要る側が増える(取り込みと、同意の撤回)。
        if placement_stored is not None:
            if anchor_placement is not None and anchor_placement != placement_stored:
                raise ValueError(
                    f"この箱のファイルは anchor_placement={placement_stored!r} で作られている"
                    f"(渡された値: {anchor_placement!r})")
            self.anchor_placement = placement_stored
        else:
            self.anchor_placement = anchor_placement or "plain"
            if self.anchor_placement not in ("plain", "blind"):
                raise ValueError(f'anchor_placement は "plain" か "blind": {anchor_placement!r}')
            if not read_only:
                self.db.execute("INSERT INTO meta VALUES('anchor_placement', ?)",
                                (self.anchor_placement,))

        # 取り込みの途中で落ちたことを記録するか(既定は記録する)。
        # 区画の大きさや記号の共有と違い、**食い違ってもエラーにしない**——表は常に在って、
        # 書くかどうかだけの違いなので、設定が合わなくても読み書きは壊れないため。後から
        # 変えてよい。ただし切っている間に入れた断片には記録が無いので、その分は照合しても
        # 事故か正当かを見分けられない(BoxReconcile.scan() が設定を併せて報告する)。
        if "record_intent" in stored:
            self.record_intent = bool(stored["record_intent"])
            if record_intent is not None and bool(record_intent) != self.record_intent:
                if read_only:
                    raise ValueError("読み取り専用では record_intent を変えられない")
                self.record_intent = bool(record_intent)
                self.db.execute("UPDATE meta SET v=? WHERE k='record_intent'",
                                ("1" if self.record_intent else "0",))
        else:
            self.record_intent = True if record_intent is None else bool(record_intent)
            if not read_only:
                self.db.execute("INSERT INTO meta VALUES('record_intent', ?)",
                                ("1" if self.record_intent else "0",))

        self.box_size = self.sub_slot_size * self.sub_slots_per_box  # 端数の無駄が出ない
        self.sub_payload_max = self.sub_slot_size - 1                # 先頭1バイトは長さ
        self.full_mask = (1 << self.sub_slots_per_box) - 1
        if not read_only:
            self.db.commit()

    # --- 区画の読み書き(箱1個分のバイト列の中の、1区画を扱う) ---
    def _new_box_payload(self) -> bytes:
        """空の箱の中身。全区画をランダムなバイト列で埋める(使用中/未使用を外見で区別させないため)。"""
        return os.urandom(self.box_size)

    def _write_sub(self, blob: bytes, sub_slot: int, value: bytes) -> bytes:
        if len(value) > self.sub_payload_max:
            raise ValueError(f"区画に入らない大きさ: {len(value)} > {self.sub_payload_max}")
        # 余白はゼロ埋めではなくランダム埋め(短い値と空き区画を統計的に近づけるため)
        chunk = (bytes([len(value)]) + value
                 + os.urandom(self.sub_payload_max - len(value)))
        start = sub_slot * self.sub_slot_size
        return blob[:start] + chunk + blob[start + self.sub_slot_size:]

    def _read_sub(self, blob: bytes, sub_slot: int) -> bytes:
        start = sub_slot * self.sub_slot_size
        chunk = blob[start:start + self.sub_slot_size]
        return chunk[1:1 + chunk[0]]

    def _clear_sub(self, blob: bytes, sub_slot: int) -> bytes:
        """区画を消す: ランダムなバイト列で上書きする(消した中身を残さない)。"""
        start = sub_slot * self.sub_slot_size
        return blob[:start] + os.urandom(self.sub_slot_size) + blob[start + self.sub_slot_size:]

    # --- 箱の物理位置(詰める時にランダムな空きを選ぶ=詰める時のシャッフル) ---
    def _free_box_slot(self):
        used = {r[0] for r in self.db.execute("SELECT slot FROM boxes")}
        ceiling = max(used) + 1 if used else 0
        free = [s for s in range(ceiling) if s not in used]
        return random.choice(free) if free else ceiling

    def _room_box(self, exclude=None):
        """空き区画のある箱を1つ探す(複数あればランダムに選ぶ)。無ければ None。"""
        if exclude is None:
            rows = self.db.execute("SELECT box_id FROM boxes WHERE occupied_mask<>?",
                                   (self.full_mask,)).fetchall()
        else:
            rows = self.db.execute(
                "SELECT box_id FROM boxes WHERE occupied_mask<>? AND box_id<>?",
                (self.full_mask, exclude)).fetchall()
        candidates = [r[0] for r in rows]
        return random.choice(candidates) if candidates else None

    def _free_sub_slot(self, mask):
        free = [i for i in range(self.sub_slots_per_box) if not (mask & (1 << i))]
        return random.choice(free)

    # --- 詰める・取り出す ---
    def put(self, value: bytes, anchors, open_salt: bytes) -> bytes:
        """断片を1つ詰める。既存の箱に空き区画があればそこに、無ければ新しい箱を作る。
        戻り値は item_id(意味を持たない乱数)。"""
        box_id = self._room_box()
        if box_id is None:
            box_id = secrets.token_bytes(ID_SIZE)
            self.db.execute("INSERT INTO boxes VALUES(?,?,?,?)",
                            (box_id, self._free_box_slot(), 0, self._new_box_payload()))
            mask = 0
        else:
            mask = self.db.execute("SELECT occupied_mask FROM boxes WHERE box_id=?",
                                   (box_id,)).fetchone()[0]

        sub_slot = self._free_sub_slot(mask)
        payload = self.db.execute("SELECT payload FROM boxes WHERE box_id=?",
                                  (box_id,)).fetchone()[0]
        payload = self._write_sub(payload, sub_slot, value)
        self.db.execute("UPDATE boxes SET occupied_mask=?, payload=? WHERE box_id=?",
                        (mask | (1 << sub_slot), payload, box_id))

        item_id = secrets.token_bytes(ID_SIZE)
        self.db.execute("INSERT INTO items VALUES(?,?,?,?,?)",
                        (item_id, box_id, sub_slot, json.dumps(anchors), open_salt))
        return item_id

    def get(self, item_id: bytes):
        """(値, アンカー, open_salt) を返す。無ければ None。"""
        r = self.db.execute(
            "SELECT box_id, sub_slot, anchors, open_salt FROM items WHERE item_id=?",
            (item_id,)).fetchone()
        if r is None:
            return None
        payload = self.db.execute("SELECT payload FROM boxes WHERE box_id=?", (r[0],)).fetchone()
        if payload is None:
            return None
        return self._read_sub(payload[0], r[1]), [tuple(a) for a in json.loads(r[2])], r[3]

    def set_key_check(self, value: str) -> None:
        """鍵の照合値を記録する(commit は呼ぶ側)。鍵そのものではなく、鍵から作った値。

        置く理由: これが無いと、鍵を取り違えて開いたときに、黙って読めなくなる
        ("blind" の箱では検索は通って開封だけ None が返る)。理由の分からない
        「一覧には出るのに中身が読めない」状態を避けるため、開いた時点で気づけるようにする。
        鍵は32バイトなので、この値から鍵を総当たりすることは現実的でない。
        """
        self.db.execute("INSERT OR REPLACE INTO meta VALUES('key_check', ?)", (value,))
        self.key_check = value

    def mark_pending(self, item_id: bytes, owed: int) -> None:
        """「この断片は、糸を owed 行ぶん書く予定だ」と記録する(commit は呼ぶ側)。"""
        self.db.execute("INSERT OR REPLACE INTO pending VALUES(?,?)", (item_id, owed))

    def clear_pending(self, item_id: bytes) -> None:
        """予定を書き終えたので、記録を消す(commit は呼ぶ側)。"""
        self.db.execute("DELETE FROM pending WHERE item_id=?", (item_id,))

    def counts(self) -> dict:
        """箱の数と断片の数(整理が要るかの判断材料)。中身は返さない。"""
        return {"boxes": self.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0],
                "items": self.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]}

    def all_anchors(self):
        """全断片の (item_id, アンカーのJSON) を返す。値そのものは返さない。
        照合と鍵の入れ替えに要る——窓口が箱の内側に生SQLで手を伸ばさずに済むように。"""
        return self.db.execute("SELECT item_id, anchors FROM items").fetchall()

    def pending_rows(self):
        """残っている予定を [(item_id, owed), ...] で返す。平常時は空。"""
        return [(r[0], r[1]) for r in
                self.db.execute("SELECT item_id, owed FROM pending").fetchall()]

    def salt(self, item_id: bytes):
        r = self.db.execute("SELECT open_salt FROM items WHERE item_id=?", (item_id,)).fetchone()
        return None if r is None else r[0]

    def set_value(self, item_id: bytes, value: bytes, open_salt: bytes) -> bool:
        """中身を書き換え、開封カギの作り直し用に salt も新しくする。"""
        r = self.db.execute("SELECT box_id, sub_slot FROM items WHERE item_id=?",
                            (item_id,)).fetchone()
        if r is None:
            return False
        box_id, sub_slot = r
        payload = self.db.execute("SELECT payload FROM boxes WHERE box_id=?",
                                  (box_id,)).fetchone()[0]
        self.db.execute("UPDATE boxes SET payload=? WHERE box_id=?",
                        (self._write_sub(payload, sub_slot, value), box_id))
        self.db.execute("UPDATE items SET open_salt=? WHERE item_id=?", (open_salt, item_id))
        return True

    def set_anchors(self, item_id: bytes, anchors) -> None:
        self.db.execute("UPDATE items SET anchors=? WHERE item_id=?",
                        (json.dumps(anchors), item_id))

    def delete(self, item_id: bytes) -> bool:
        r = self.db.execute("SELECT box_id, sub_slot FROM items WHERE item_id=?",
                            (item_id,)).fetchone()
        if r is None:
            return False
        box_id, sub_slot = r
        mask, payload = self.db.execute(
            "SELECT occupied_mask, payload FROM boxes WHERE box_id=?", (box_id,)).fetchone()
        payload = self._clear_sub(payload, sub_slot)
        mask &= ~(1 << sub_slot)
        if mask == 0:
            self.db.execute("DELETE FROM boxes WHERE box_id=?", (box_id,))
        else:
            self.db.execute("UPDATE boxes SET occupied_mask=?, payload=? WHERE box_id=?",
                            (mask, payload, box_id))
        self.db.execute("DELETE FROM items WHERE item_id=?", (item_id,))
        return True

    # --- 孤児掃除のタイミングでの全体シャッフル(箱の物理位置だけ並べ替える) ---
    def shuffle(self):
        rows = self.db.execute("SELECT box_id FROM boxes").fetchall()
        new_slots = list(range(len(rows)))
        random.shuffle(new_slots)
        for (box_id,), new_slot in zip(rows, new_slots):
            self.db.execute("UPDATE boxes SET slot=? WHERE box_id=?", (new_slot, box_id))
        self.db.commit()

    # --- 箱内コンパクション: スカスカな箱同士の中身をまとめ直し、空になった箱を消す ---
    def compact(self):
        """空き区画の多い箱から順に、中身を他の箱へ移せるだけ移す。
        移しきれて空になった箱は消す(物理位置が空く)。移せなかった分はその箱に残す。

        移し先は、空きのある箱からランダムに選ぶ(置き場所を散らすため。ここを
        「最初に見つかった箱」にすると置き場所が読めるようになるので、選び方は変えない)。
        ただし**候補を毎回読み直さない**: 以前は断片を1つ移すたびに箱の表を全部
        走査していて、1万件で のべ144万行を読んで2秒かかっていた(実測)。
        compact の間だけ候補を手元に持ち、箱が埋まったり空いたりしたら更新する。
        """
        rows = self.db.execute(
            "SELECT box_id, occupied_mask FROM boxes WHERE occupied_mask<>0 AND occupied_mask<>?",
            (self.full_mask,)).fetchall()
        rows.sort(key=lambda r: bin(r[1]).count("1"))  # 立っているビットが少ない箱から

        # 空きのある箱の一覧(compact の間だけ手元に持つ)。満杯の箱は入っていない。
        # 並び(集合ではなく)で持つ: random.choice を一定時間で済ませるため。
        # 集合にして毎回 sorted すると、それ自体が箱の数に比例して、二乗の伸びが残る
        # (実測で確認した)。
        room = [r[0] for r in self.db.execute(
            "SELECT box_id FROM boxes WHERE occupied_mask<>?", (self.full_mask,))]

        for box_id, _ in rows:
            row = self.db.execute("SELECT occupied_mask, payload FROM boxes WHERE box_id=?",
                                  (box_id,)).fetchone()
            if row is None:
                continue
            mask, payload = row
            # 自分自身は移し先にしない。一覧から外しておけば、1件ごとに除く必要がない。
            if box_id in room:
                room.remove(box_id)
            for sub_slot in [i for i in range(self.sub_slots_per_box) if mask & (1 << i)]:
                dest = random.choice(room) if room else None
                if dest is None:
                    break
                item = self.db.execute(
                    "SELECT item_id FROM items WHERE box_id=? AND sub_slot=?",
                    (box_id, sub_slot)).fetchone()
                if item is None:
                    continue
                value = self._read_sub(payload, sub_slot)
                dest_mask, dest_payload = self.db.execute(
                    "SELECT occupied_mask, payload FROM boxes WHERE box_id=?", (dest,)).fetchone()
                dest_sub = self._free_sub_slot(dest_mask)
                dest_payload = self._write_sub(dest_payload, dest_sub, value)
                self.db.execute("UPDATE boxes SET occupied_mask=?, payload=? WHERE box_id=?",
                                (dest_mask | (1 << dest_sub), dest_payload, dest))
                self.db.execute("UPDATE items SET box_id=?, sub_slot=? WHERE item_id=?",
                                (dest, dest_sub, item[0]))
                if dest_mask | (1 << dest_sub) == self.full_mask:
                    room.remove(dest)               # 満杯になったので候補から外す
                mask &= ~(1 << sub_slot)
                payload = self._clear_sub(payload, sub_slot)

            if mask == 0:
                self.db.execute("DELETE FROM boxes WHERE box_id=?", (box_id,))
            else:
                self.db.execute("UPDATE boxes SET occupied_mask=?, payload=? WHERE box_id=?",
                                (mask, payload, box_id))
                if mask != self.full_mask:
                    room.append(box_id)             # まだ空きがあるので戻す
        self.db.commit()

    def commit(self):
        if not self.read_only:
            self.db.commit()

    def close(self):
        self.commit()
        self.db.close()


class BoxMaintenance:
    """箱のファイルだけを開く、保守用の入り口(BoxVault の薄い包み)。

    shuffle() も compact() も、実際に触るのは箱のファイルだけなので、整理を担当する人に
    糸(linker.db)も語彙表(lexicon.json)も渡さずに、保守作業だけを任せられる。
    master_key も要らない(中身の読み書きはしないため)。区画の大きさはファイルから読む。

    なお、箱のファイルを持つ以上、断片そのものは読めてしまう(1つ1つは意味を持たない
    破片だが、読めないわけではない)。隠せるのは「どれが同じキーワードのものか」の方。
    """

    def __init__(self, path):
        self.vault = BoxVault(path)

    def shuffle(self):
        """箱の物理位置を並べ替える。"""
        self.vault.shuffle()

    def compact(self):
        """スカスカな箱同士の中身をまとめ直し、空になった箱を消す。"""
        self.vault.compact()

    def stats(self) -> dict:
        """整理が要るかを判断するための数字(中身には触らない)。"""
        n = self.vault.counts()
        boxes, items = n["boxes"], n["items"]
        capacity = boxes * self.vault.sub_slots_per_box
        return {"boxes": boxes, "items": items, "capacity": capacity,
                "fill": (items / capacity) if capacity else 0.0,
                "sub_slot_size": self.vault.sub_slot_size,
                "sub_slots_per_box": self.vault.sub_slots_per_box}

    def close(self):
        self.vault.close()


class BoxLinker:
    """対応表(糸): どのキーワードのアイテムかと、その場所(item_id)。
    リンクの側のアンカーと、探索カギの salt を持つ。断片そのものは持たない。"""

    def __init__(self, path, read_only=False, shared_keyword_symbols=None,
                 shared=False):
        """read_only=True なら sqlite 自体が書き込みを拒む(既に在るファイルにのみ)。

        shared_keyword_symbols は、キーワード記号を共有するか(最適化)の設定。
        区画の大きさと同じく、このファイル自身(meta表)が覚える——書く側と読む側で
        食い違うと検索が空振りするので、渡し間違いを起こさないため。
          True (既定)  名前ごとに記号1つ。1回引けば全部取れる(最適化アリ)
          False        糸の1行ごとに別の記号。引くには記号の列を全部辿る(最適化ナシ)
        """
        self.read_only = read_only
        if read_only:
            self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                      check_same_thread=not shared)
            row = self.db.execute(
                "SELECT v FROM meta WHERE k='shared_keyword_symbols'").fetchone()
            self.shared_keyword_symbols = (row is None) or row[0] == "1"
            return
        self.db = sqlite3.connect(path, check_same_thread=not shared)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS links("
            "kw_sym TEXT, seq INTEGER, item_id BLOB, anchors TEXT,"
            "PRIMARY KEY(kw_sym, seq)) WITHOUT ROWID")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS search_keys(purpose_sym TEXT PRIMARY KEY, salt BLOB)")

        row = self.db.execute(
            "SELECT v FROM meta WHERE k='shared_keyword_symbols'").fetchone()
        if row is not None:
            stored = row[0] == "1"
            if shared_keyword_symbols is not None and bool(shared_keyword_symbols) != stored:
                raise ValueError(
                    f"この糸のファイルは shared_keyword_symbols={stored} で作られている"
                    f"(渡された値: {bool(shared_keyword_symbols)})")
            self.shared_keyword_symbols = stored
        else:
            self.shared_keyword_symbols = (True if shared_keyword_symbols is None
                                           else bool(shared_keyword_symbols))
            self.db.execute("INSERT INTO meta VALUES('shared_keyword_symbols', ?)",
                            ("1" if self.shared_keyword_symbols else "0",))
        self.db.commit()

    def next_seq(self, kw_sym):
        r = self.db.execute("SELECT MAX(seq) FROM links WHERE kw_sym=?", (kw_sym,)).fetchone()[0]
        return 0 if r is None else r + 1

    def add(self, kw_sym, item_id: bytes, anchors):
        self.db.execute("INSERT INTO links VALUES(?,?,?,?)",
                        (kw_sym, self.next_seq(kw_sym), item_id, json.dumps(anchors)))

    def rows(self, kw_sym):
        """そのキーワードに結ばれた (seq, item_id, アンカー) を返す。"""
        for seq, item_id, a in self.db.execute(
                "SELECT seq, item_id, anchors FROM links WHERE kw_sym=? ORDER BY seq", (kw_sym,)):
            yield seq, item_id, [tuple(x) for x in json.loads(a)]

    def rows_for_item(self, item_id: bytes):
        """そのアイテムに結ばれた (kw_sym, seq, アンカー) を返す。"""
        for kw_sym, seq, a in self.db.execute(
                "SELECT kw_sym, seq, anchors FROM links WHERE item_id=?", (item_id,)):
            yield kw_sym, seq, [tuple(x) for x in json.loads(a)]

    def set_anchors(self, kw_sym, seq, anchors):
        self.db.execute("UPDATE links SET anchors=? WHERE kw_sym=? AND seq=?",
                        (json.dumps(anchors), kw_sym, seq))

    def delete_item(self, item_id: bytes):
        self.db.execute("DELETE FROM links WHERE item_id=?", (item_id,))

    def all_rows(self):
        """糸の全行 (kw_sym, seq, item_id, アンカーのJSON) を返す。照合に要る。"""
        return self.db.execute(
            "SELECT kw_sym, seq, item_id, anchors FROM links").fetchall()

    def delete_row(self, kw_sym, seq) -> None:
        """糸の1行だけ消す(何も無い先を指している行の片付けに要る)。"""
        self.db.execute("DELETE FROM links WHERE kw_sym=? AND seq=?", (kw_sym, seq))

    def set_search_salt(self, purpose_sym, salt: bytes):
        self.db.execute(
            "INSERT INTO search_keys VALUES(?,?) "
            "ON CONFLICT(purpose_sym) DO UPDATE SET salt=excluded.salt", (purpose_sym, salt))

    def search_salt(self, purpose_sym):
        r = self.db.execute("SELECT salt FROM search_keys WHERE purpose_sym=?",
                            (purpose_sym,)).fetchone()
        return None if r is None else r[0]

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()



# ===== 介入ルート(窓口) =====
# データベースへの介入の仕方ごとに、窓口を分ける。それぞれ、その介入に要る置き場だけを
# 渡して作る。渡されなかった置き場には、構造上たどり着けない(権限で縛るのではなく、
# 持っていないから出来ない)。どの窓口を誰に渡すかは NattoDB の外で決める——役職
# (技術者・管理職・一般職)は運用主体ごとに違うので、ここでは固定しない。

def _stored_anchor_sym(vault, keys, item_id: bytes, sym: str) -> str:
    """箱の側に書くアンカーの記号。"plain" ならそのまま、"blind" なら item ごとに変える。

    鍵を使わずに目隠ししても意味が無い——記号は4バイト(2^32通り)しかないので、
    箱だけを盗んだ側が総当たりできる(Pythonだけで1時間弱。1つ割れれば残りは1回ずつ)。
    だから master_key を使う。その代わり、鍵が要る側が増える。
    """
    if vault.anchor_placement == "plain":
        return sym
    if keys is None:
        raise RuntimeError(
            'anchor_placement="blind" の箱では master_key が要る'
            "(箱の側のアンカーを item ごとに目隠しするため)")
    keys.require()
    return keys.derive(b"anchor", item_id, sym.encode()).hex()[:16]


def _keyword_entry_keys(lex, keyword: str):
    """最適化ナシの時、そのキーワードに割り当てた記号の、語彙表での見出しを並べる。"""
    return sorted(lex.names(prefix=f"{KW_PREFIX}{keyword}#"))


def _keyword_write_symbol(lex, keyword: str, shared: bool) -> str:
    """書く時に使う記号。共有する設定なら名前ごとに1つ、しない設定なら毎回新しく作る。"""
    if shared:
        return lex.symbol(KW_PREFIX + keyword, create=True)
    n = len(_keyword_entry_keys(lex, keyword))
    return lex.symbol(f"{KW_PREFIX}{keyword}#{n}", create=True)


def _keyword_read_symbols(lex, keyword: str, shared: bool):
    """引く時に辿る記号の列。共有する設定なら1つ、しない設定ならその名前の分を全部。"""
    if shared:
        sym = lex.symbol(KW_PREFIX + keyword)
        return [] if sym is None else [sym]
    return [lex.symbol(k) for k in _keyword_entry_keys(lex, keyword)]


def _require_purpose(lex, name: str) -> str:
    """既に登録されている目的ラベルの記号を返す。未登録ならエラー(勝手に作らない)。"""
    sym = lex.symbol(name, create=False)
    if sym is None:
        raise ValueError(
            f"登録されていない目的ラベル: {name}(先に目的ラベルの登録が必要)")
    return sym


class BoxKeys:
    """master_key を持ち、カギの計算だけをする部品。

    これを渡された窓口だけが、カギの要る介入(取り込み・読み出し・カギの発行・消す)を
    できる。master_key はデータのファイルには保存しない。
    """

    def __init__(self, master_key: bytes = None):
        self.master_key = master_key

    def require(self):
        if self.master_key is None:
            raise RuntimeError(
                "master_keyが無い(generate_master_key()で作って渡す。"
                "データのファイルとは別の場所で保管すること)")

    def derive(self, *parts: bytes) -> bytes:
        """HMAC-SHA256(master_key, parts) を計算する(先頭 TOKEN_SIZE バイトに切り詰め)。
        各partは長さを前置してから連結する(部品の境界があいまいにならないように)。"""
        self.require()
        h = hmac.new(self.master_key, digestmod=hashlib.sha256)
        for part in parts:
            h.update(len(part).to_bytes(2, "big"))
            h.update(part)
        return h.digest()[:TOKEN_SIZE]

    def check_value(self) -> str:
        """この鍵の照合値。鍵そのものは出てこない。"""
        return self.derive(b"keycheck").hex()

    def search_token(self, purpose_sym: str, salt: bytes) -> bytes:
        return self.derive(b"search", purpose_sym.encode(), salt)

    def open_token(self, item_id: bytes, salt: bytes) -> bytes:
        return self.derive(b"open", item_id, salt)

    def open_key(self, purpose_sym: str, item_id: bytes, salt: bytes) -> str:
        return f"{purpose_sym}:{self.open_token(item_id, salt).hex()}:{item_id.hex()}"


def _box_active(vault, keys, item_id: bytes, anchors, sym: str, now) -> bool:
    """箱の側のアンカーで、その用途が効いているかを見る(目隠しを通して比べる)。"""
    return _active(anchors, _stored_anchor_sym(vault, keys, item_id, sym), now)


def _find(vault, keys, open_key: str):
    """開封カギを確かめ、(item_id, 目的記号) を返す。合わなければ None。"""
    try:
        sym, token_hex, item_hex = open_key.split(":", 2)
        token, item_id = bytes.fromhex(token_hex), bytes.fromhex(item_hex)
    except ValueError:
        return None
    salt = vault.salt(item_id)
    if salt is None:
        return None
    if not hmac.compare_digest(keys.open_token(item_id, salt), token):
        return None
    return item_id, sym


class BoxPurposes:
    """用途の線引き: 目的ラベルを定義・改名する。語彙表だけを持ち、master_key も要らない。
    断片にも糸にも、構造上まったく触れない。"""

    def __init__(self, lex):
        self.lex = lex

    def register(self, name: str) -> str:
        """新しい目的ラベルを登録する。既に登録済みなら、その記号をそのまま返す。"""
        return self.lex.symbol(name, create=True)

    def rename(self, old_name: str, new_name: str) -> None:
        """表示名だけを付け替える。記号は変わらないので、アンカーもカギも壊れない。

        既に使われている名前へは付け替えない。許すと二つ壊れる(測定済み):
          - 付け替え先の名前が、別の用途の記号を指すようになる。その名前で探索カギを
            もらった読み手が、見てはいけない断片を読めてしまう。
          - 上書きされた側の記号が語彙表から消える。その用途の断片は箱に残ったまま、
            どの名前からも引けなくなる(見つけられないので、消すこともできない)。
        キーワードの見出し(kw:…)も、用途ではないので触らない。
        """
        for name in (old_name, new_name):
            if name.startswith(KW_PREFIX):
                raise ValueError(f"キーワードの見出しは用途ではない: {name}")
        if self.lex.symbol(old_name) is None:
            raise ValueError(f"登録されていない目的ラベル: {old_name}")
        if self.lex.symbol(new_name) is not None:
            raise ValueError(
                f"その名前は既に使われている: {new_name}"
                "(上書きすると、別の用途の断片が読めてしまい、"
                "上書きされた側の断片はどの名前からも引けなくなる)")
        self.lex.rename(old_name, new_name)

    def names(self):
        """用途の名前だけを返す。キーワードの見出し(kw:…)は混ぜない——混ぜると、
        用途の一覧を見るつもりの相手に、保管した人名を全部渡すことになるため。"""
        return sorted(self.lex.names(exclude_prefix=KW_PREFIX))


class BoxKeyIssuer:
    """読み出し権限の配布: 目的ラベルごとの探索カギを発行する。
    糸(saltだけ)と語彙表とカギを持つ。断片は読めないし、糸の中身もたぐれない。"""

    def __init__(self, linker, lex, keys):
        self.linker = linker
        self.lex = lex
        self.keys = keys

    def issue(self, purpose: str) -> str:
        """作り直すと、その目的の古い探索カギは効かなくなる。"""
        sym = _require_purpose(self.lex, purpose)
        salt = secrets.token_bytes(SALT_SIZE)
        self.linker.set_search_salt(sym, salt)
        self.linker.commit()
        return f"{sym}:{self.keys.search_token(sym, salt).hex()}"


class BoxWriter:
    """取り込み: 断片を1つ詰め、キーワードで糸を結ぶ。**秘密を一切持たない**。

    master_key を持たない(受け取らない)。返すのは item_id だけで、開封カギは作れない
    ——読み出しの資格を発行できるのは読み出し側だけ、という形にするため。持ち出し用の
    媒体に載せても、載るのは割り方の規則と、この窓口だけで、秘密は何も載らない。

    検索も開封も出来ない(そのための手順を持たない)。ただし現状では、渡された値を
    そのまま1区画に入れる——「バラバラにしてしか書き込めない」構造には、まだなっていない。
    """

    def __init__(self, vault, linker, lex, keys=None):
        """keys は anchor_placement="blind" の箱でだけ要る。"plain"(既定)では
        渡さない——取り込み側に秘密を持たせないのが、この窓口の要点のため。"""
        self.vault = vault
        self.linker = linker
        self.lex = lex
        if keys is not None:
            self.keys = keys        # "plain" では属性ごと持たない

    def put(self, value: bytes, purpose: str, keywords=(), now=None) -> str:
        """戻り値は item_id(hex)。開封カギが要るなら、読み出し側に発行してもらう。"""
        if now is None:
            raise ValueError("時刻を渡すこと")
        sym = _require_purpose(self.lex, purpose)
        anchors = [(sym, now)]
        open_salt = secrets.token_bytes(SALT_SIZE)
        if self.vault.anchor_placement == "plain":
            item_id = self.vault.put(value, anchors, open_salt)
        else:
            # item_id は入れてみないと決まらないので、入れてから目隠しを書き直す
            item_id = self.vault.put(value, anchors, open_salt)
            self.vault.set_anchors(
                item_id, [(_stored_anchor_sym(self.vault, getattr(self, 'keys', None),
                                              item_id, sym), now)])
        if keywords and self.vault.record_intent:
            # 断片と「糸を何行書く予定か」を、箱の側の一つの書き込みで確定させる
            self.vault.mark_pending(item_id, len(keywords))
        for kw in keywords:
            self.linker.add(
                _keyword_write_symbol(self.lex, kw, self.linker.shared_keyword_symbols),
                item_id, anchors)
        self.vault.commit()
        self.linker.commit()
        if keywords and self.vault.record_intent:
            self.vault.clear_pending(item_id)   # 糸まで書き終えたので、予定を消す
            self.vault.commit()
        return item_id.hex()


class BoxReader:
    """読み出し: 探索カギで検索し、開封カギで中身を読む。書き込みの手順は持たない。

    検索は糸の側のアンカーを、開封はアイテムの側のアンカーを確かめる
    (両方そろって初めて結ばれる)。
    """

    def __init__(self, vault, linker, lex, keys):
        self.vault = vault
        self.linker = linker
        self.lex = lex
        self.keys = keys

    def _check_search_key(self, search_key: str):
        """合っていれば目的ラベルの記号を返す。合わなければ None。"""
        try:
            sym, token_hex = search_key.split(":", 1)
            token = bytes.fromhex(token_hex)
        except ValueError:
            return None
        salt = self.linker.search_salt(sym)
        if salt is None:
            return None
        if not hmac.compare_digest(self.keys.search_token(sym, salt), token):
            return None
        return sym

    def search(self, keyword: str, search_key: str, now=None):
        """一致したアイテムの item_id(hex)を返す。探索カギが無効なら、件数も含めて
        何も返さない。これだけでは中身は読めない(開封カギが別に要る)。"""
        if now is None:
            raise ValueError("時刻を渡すこと")
        sym = self._check_search_key(search_key)
        if sym is None:
            return []
        found = []
        for kw_sym in _keyword_read_symbols(self.lex, keyword,
                                           self.linker.shared_keyword_symbols):
            found.extend(item_id.hex() for _, item_id, la in self.linker.rows(kw_sym)
                         if _active(la, sym, now))
        return found

    def issue_open_key(self, item_id_hex: str, purpose: str) -> str:
        """そのアイテムの開封カギを発行する。読み出しの資格を発行できるのは、鍵を持つ
        この側だけ(取り込み側は item_id しか返せない)。"""
        sym = _require_purpose(self.lex, purpose)
        item_id = bytes.fromhex(item_id_hex)
        salt = self.vault.salt(item_id)
        if salt is None:
            raise ValueError(f"そのアイテムが無い: {item_id_hex}")
        return self.keys.open_key(sym, item_id, salt)

    def open(self, open_key: str, now=None):
        if now is None:
            raise ValueError("時刻を渡すこと")
        found = _find(self.vault, self.keys, open_key)
        if found is None:
            return None
        item_id, sym = found
        got = self.vault.get(item_id)
        if got is None:
            return None
        value, va, _ = got
        return value if _box_active(self.vault, self.keys, item_id, va, sym, now) else None

    def update(self, open_key: str, value: bytes, now=None):
        """中身を書き換え、開封カギも作り直す(古いカギは効かなくなる)。
        戻り値は新しい開封カギ。合わなければ None。

        注: これは既にあるアイテムの書き換えで、取り込み(新規)とは別の介入。
        開封カギを持っている人だけが出来る。
        """
        if self.open(open_key, now) is None:
            return None
        item_id, sym = _find(self.vault, self.keys, open_key)
        new_salt = secrets.token_bytes(SALT_SIZE)
        if not self.vault.set_value(item_id, value, new_salt):
            return None
        self.vault.commit()
        return self.keys.open_key(sym, item_id, new_salt)


class BoxConsent:
    """同意を外す側だけ: アンカーを外す(即時・両側)。

    master_key は要らない——断片の中身は読めないし、カギも発行できない。そして
    **外すのに鍵を要求しない**のは意図したこと。鍵を持たない相手が同意の撤回を
    実行できなくなる方が困るため。減らす方向なので、これで越境は作れない。

    付け足す側(widen)はこの窓口に無い。BoxGrant に分けてある——鍵を持たない窓口で
    付け足せると、別の用途の読み手に断片を渡せてしまうため(測定済み)。権限の確認で
    止めるのではなく、付け足す手順をこの窓口に持たせないことで分けている。
    """

    def __init__(self, vault, linker, lex, keys=None):
        """keys は anchor_placement="blind" の箱でだけ要る。"plain"(既定)では
        渡さない——撤回に鍵を要求しないのが、この窓口の要点のため。"""
        self.vault = vault
        self.linker = linker
        self.lex = lex
        if keys is not None:
            self.keys = keys        # "plain" では属性ごと持たない

    def narrow(self, item_id_hex: str, purpose: str) -> None:
        """外すのは即時・両側。"""
        sym = self.lex.symbol(purpose)
        if sym is None:
            return
        item_id = bytes.fromhex(item_id_hex)
        got = self.vault.get(item_id)
        if got is not None:
            box_sym = _stored_anchor_sym(self.vault, getattr(self, "keys", None), item_id, sym)
            self.vault.set_anchors(item_id, [a for a in got[1] if a[0] != box_sym])
        for kw_sym, seq, la in list(self.linker.rows_for_item(item_id)):
            self.linker.set_anchors(kw_sym, seq, [a for a in la if a[0] != sym])
        self.vault.commit()
        self.linker.commit()


class BoxGrant:
    """同意を付け足す側だけ: アンカーを付け足す(now + wait から効く。時間防御)。

    外す側(BoxConsent)から分けてある。鍵を持たない窓口で付け足せると、人事の断片を
    経理の用途に付け足して、経理の探索カギを持つ読み手に読ませる——という越境が、鍵も
    時間防御も通らずに作れてしまうため(実測で確認した)。

    なので master_key を要求する。時間防御(付け足しは待ってから効く)と合わせて、
    「鍵を持っていても、変更には時間がかかる」形になる。
    """

    def __init__(self, vault, linker, lex, keys, wait=WAIT):
        self.vault = vault
        self.linker = linker
        self.lex = lex
        self.keys = keys
        self.wait = wait

    def widen(self, item_id_hex: str, purpose: str, now=None, side="both") -> None:
        """付け足しは now + wait から効く。side は "both"・"item"・"link"。"""
        if now is None:
            raise ValueError("時刻を渡すこと")
        self.keys.require()
        sym = _require_purpose(self.lex, purpose)
        at = now + self.wait
        item_id = bytes.fromhex(item_id_hex)
        if side in ("both", "item"):
            got = self.vault.get(item_id)
            box_sym = _stored_anchor_sym(self.vault, self.keys, item_id, sym)
            if got is not None and not any(s == box_sym for s, _ in got[1]):
                self.vault.set_anchors(item_id, got[1] + [(box_sym, at)])
        if side in ("both", "link"):
            for kw_sym, seq, la in list(self.linker.rows_for_item(item_id)):
                if not any(s == sym for s, _ in la):
                    self.linker.set_anchors(kw_sym, seq, la + [(sym, at)])
        self.vault.commit()
        self.linker.commit()


class BoxEraser:
    """消す: 断片も糸も消す。開封カギを持っている分だけ消せる。
    語彙表は持たない(用途の定義には触れない)。"""

    def __init__(self, vault, linker, keys):
        self.vault = vault
        self.linker = linker
        self.keys = keys

    def delete(self, open_key: str) -> bool:
        found = _find(self.vault, self.keys, open_key)
        if found is None:
            return False
        item_id, _ = found
        ok = self.vault.delete(item_id)
        self.linker.delete_item(item_id)
        self.vault.commit()
        self.linker.commit()
        return ok


class BoxReconcile:
    """箱と糸を突き合わせて、食い違いを報告する介入ルート。

    置き場をまたぐ書き込みは一つにまとまらないので、途中で落ちると半端な状態が残る。
    読み出しはどの半端な状態でも item の側で止まる(中身が意図より見えることはない)が、
    辿れない断片や、何も無い先を指す糸の行が残る。それを見つけるのがこの窓口。

    **直さない。** 報告するだけで、消すかどうかは呼ぶ側が決める。片側だけのアンカーは
    widen(side="item") で正当に作れるし、糸を持たない断片も keywords なしで正当に
    作れる——どれが事故でどれが意図かは、この窓口には判らないため。判るのは、箱の
    pending(取り込みの途中で落ちた記録)が残っているものだけ。

    箱と糸の両方を持つので、**これを渡された側は糸を辿れる**(断片の値も読める)。
    誰に渡すかは、運用する側が決めること——この作りでは決めない。
    語彙表と master_key は持たないので、用途名・キーワード名は読めず、カギも作れない。
    """

    def __init__(self, vault, linker):
        self.vault = vault
        self.linker = linker

    def scan(self) -> dict:
        """食い違いを数えて返す。中身は変えない。

        unfinished  取り込みの途中で落ちた断片 [(item_id_hex, 予定行数, 実際の行数)]
        stale_mark  糸は書けていたのに、予定の記録だけ残っているもの [item_id_hex]
        dangling    箱に無い断片を指す糸の行 [(kw_sym, seq, item_id_hex)]
        anchor_gaps アンカーが箱と糸で食い違う [(item_id_hex, kw_sym, seq, 箱だけ, 糸だけ)]
        linkless    糸の行を1つも持たない断片の数(keywords なしなら正当なので、数だけ)
        """
        items = dict(self.vault.all_anchors())
        rows = self.linker.all_rows()

        per_item = {}
        for kw_sym, seq, item_id, la in rows:
            per_item.setdefault(item_id, []).append((kw_sym, seq, la))

        unfinished, stale_mark = [], []
        for item_id, owed in self.vault.pending_rows():
            have = len(per_item.get(item_id, ()))
            if have < owed:
                unfinished.append((item_id.hex(), owed, have))
            else:
                stale_mark.append(item_id.hex())

        dangling = [(kw_sym, seq, item_id.hex())
                    for kw_sym, seq, item_id, _ in rows if item_id not in items]

        gaps = []
        blinded = self.vault.anchor_placement != "plain"
        for item_id, ia in items.items():
            if blinded:
                break          # 目隠しされているので、箱と糸のアンカーは比べられない
            box_set = {a[0] for a in json.loads(ia)}
            for kw_sym, seq, la in per_item.get(item_id, ()):
                link_set = {a[0] for a in json.loads(la)}
                if box_set != link_set:
                    gaps.append((item_id.hex(), kw_sym, seq,
                                 sorted(box_set - link_set), sorted(link_set - box_set)))

        linkless = sum(1 for item_id in items if item_id not in per_item)
        return {"unfinished": unfinished, "stale_mark": stale_mark,
                "dangling": dangling, "anchor_gaps": gaps, "linkless": linkless,
                "items": len(items), "links": len(rows),
                # 目隠しの箱では anchor_gaps を測れない(この窓口は語彙表も鍵も持たない)。
                # 空=食い違いなし、と読み違えないよう、測れたかどうかを返す。
                "anchor_gaps_checked": not blinded,
                # 記録を切っている店では unfinished が常に空になる。空=事故なし、と
                # 読み違えないよう、設定を併せて返す。
                "record_intent": self.vault.record_intent}

    def drop_item(self, item_id_hex: str) -> None:
        """辿れない断片を消す(呼ぶ側が決めたときだけ)。糸の行も一緒に落とす。"""
        item_id = bytes.fromhex(item_id_hex)
        self.vault.delete(item_id)
        self.vault.clear_pending(item_id)       # 予定の記録も一緒に落とす
        self.linker.delete_item(item_id)
        self.vault.commit()
        self.linker.commit()

    def drop_link(self, kw_sym: str, seq: int) -> None:
        """何も無い先を指す糸の行を消す(呼ぶ側が決めたときだけ)。"""
        self.linker.delete_row(kw_sym, seq)
        self.linker.commit()

    def clear_mark(self, item_id_hex: str) -> None:
        """書き終わっていたのに残っていた、予定の記録だけを消す。"""
        self.vault.clear_pending(bytes.fromhex(item_id_hex))
        self.vault.commit()

    def close(self):
        self.vault.close()
        self.linker.close()


class BoxStore:
    """全部入りの窓口。三つの置き場を開き、介入ルートを全部まとめて持つ。

    手軽に使う時(協働型・開発中・試験)はこれ1つで足りる。分けたい時は、置き場だけを
    開いて、渡したいルートの窓口だけを作る:

        vault, linker = BoxVault(boxes_path), BoxLinker(linker_path)
        lex, keys = Lexicon(lexicon_path), BoxKeys(master_key)
        writer = BoxWriter(vault, linker, lex, keys)   # 取り込みだけの処理に渡す
        reader = BoxReader(vault, linker, lex, keys)   # 読み出しだけの処理に渡す

    「BoxStore を渡す = 全部渡す」ということ自体が、見えている選択になる。

    read_only=True で開くと、三つの置き場を全部読み取り専用で開く。渡された側は、窓口を
    突き抜けて vault.put(...) を呼んでも書けない(sqlite と語彙表の側が拒む)。

    sub_slot_size, sub_slots_per_box は、扱う断片の典型的な大きさに合わせて、このデータ
    ベースを作る一番最初に決める(箱のファイルが覚えるので、2回目以降は渡さなくてよい)。
    時刻は呼ぶ側が渡す(時計はつながない)。
    """

    def __init__(self, root=None, master_key: bytes = None, sub_slot_size=None,
                 sub_slots_per_box=None, wait=WAIT,
                 boxes_path=None, linker_path=None, lexicon_path=None, read_only=False,
                 shared_keyword_symbols=None, record_intent=None,
                 anchor_placement=None,
                 boxes_at=None, linker_at=None, lexicon_at=None, timer=None):
        """root を渡すと、その下に三つの置き場を並べる(手軽な既定の置き方)。

        三つを別々の場所に置き分けたい時は、boxes_path・linker_path・lexicon_path を
        個別に渡す(root と混ぜてもよい。渡したものが優先される)。別のディレクトリ、
        別のマウント、別のディスクに分けられる。

        **置き場ごとに、手元のファイルか通信の先かを選べる。** boxes_at・linker_at・
        lexicon_at に (host, port) を渡すと、その置き場は通信の先のものを使う
        (place_service.py を参照)。渡さなければ手元のファイル。
        通信に出した置き場の設定(寸法や anchor_placement)は、立てた側が既に決めて
        いるので、こちらから渡すと食い違う——その組み合わせは断る。
        """
        # タイマー(read() を持つもの。clocks.TimerClock / ClockSet など)。
        # つなげば「今」はタイマーから決まり、呼ぶ側は時刻を渡せなくなる——両方を
        # 許すと、呼ぶ側がタイマーを上書きできてしまい、待ちが意味を失うため。
        # 本体 core.py の _now と同じ規則。
        self.timer = timer
        self.remote_at = {"boxes": boxes_at, "linker": linker_at, "lexicon": lexicon_at}
        if any(self.remote_at.values()):
            from .place_service import RemoteLexicon, RemoteLinker, RemoteVault
            clash = {"boxes": {"sub_slot_size": sub_slot_size,
                               "sub_slots_per_box": sub_slots_per_box,
                               "record_intent": record_intent,
                               "anchor_placement": anchor_placement},
                     "linker": {"shared_keyword_symbols": shared_keyword_symbols},
                     "lexicon": {}}
            for which, args in clash.items():
                if self.remote_at[which] is None:
                    continue
                bad = [k for k, v in args.items() if v is not None]
                if bad:
                    raise ValueError(
                        f"{which} は通信の先にあるので、{bad} は渡せない"
                        "(その設定は、置き場を立てた側が既に決めている)")
            if read_only:
                raise ValueError(
                    "読み取り専用は置き場を開くときの指定なので、通信の先には渡せない"
                    "(立てる側で --read-only を付けること)")

        def place(explicit, name, which):
            if self.remote_at[which] is not None:
                host, port = self.remote_at[which]
                return f"tcp://{host}:{port}"
            if explicit is not None:
                return explicit
            if root is None:
                raise ValueError(
                    "root を渡すか、三つの置き場(boxes_path・linker_path・lexicon_path)を"
                    "全部指定すること")
            return os.path.join(root, name)

        self.paths = {"boxes": place(boxes_path, "boxes.db", "boxes"),
                      "linker": place(linker_path, "linker.db", "linker"),
                      "lexicon": place(lexicon_path, "lexicon.json", "lexicon")}
        if not read_only:
            for which, p in self.paths.items():
                if self.remote_at[which] is None:
                    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)

        self.wait = wait
        self.read_only = read_only
        if boxes_at is not None:
            self.vault = RemoteVault(*boxes_at)
        else:
            self.vault = BoxVault(self.paths["boxes"], sub_slot_size, sub_slots_per_box,
                                  read_only=read_only, record_intent=record_intent,
                                  anchor_placement=anchor_placement)
        if linker_at is not None:
            self.linker = RemoteLinker(*linker_at)
        else:
            self.linker = BoxLinker(self.paths["linker"], read_only=read_only,
                                    shared_keyword_symbols=shared_keyword_symbols)
        if lexicon_at is not None:
            self.lex = RemoteLexicon(*lexicon_at)
        else:
            self.lex = Lexicon(self.paths["lexicon"], read_only=read_only)
        self.keys = BoxKeys(master_key)
        # 区画の大きさは箱のファイルが持っている(2回目以降は渡さなくてよい)
        self.sub_slot_size = self.vault.sub_slot_size
        self.sub_slots_per_box = self.vault.sub_slots_per_box
        self.sub_payload_max = self.vault.sub_payload_max

        # 介入ルート(ここから1つだけ取り出して渡すこともできる)
        self.purposes = BoxPurposes(self.lex)
        self._rebuild_routes()
        self.reconcile = BoxReconcile(self.vault, self.linker)
        self._check_key()

    def _rebuild_routes(self):
        """鍵を持つ窓口を作り直す(鍵を入れ替えた後に呼ぶ)。

        鍵を持つ窓口を1つでも作り直し忘れると、その窓口だけ古い鍵でカギを発行し続け、
        引いても0件になる(実際に key_issuer を忘れて、その症状が出た)。
        """
        blind = self.vault.anchor_placement != "plain"
        self.key_issuer = BoxKeyIssuer(self.linker, self.lex, self.keys)
        self.writer = BoxWriter(self.vault, self.linker, self.lex,
                                self.keys if blind else None)
        self.reader = BoxReader(self.vault, self.linker, self.lex, self.keys)
        self.consent = BoxConsent(self.vault, self.linker, self.lex,
                                  self.keys if blind else None)
        self.grant = BoxGrant(self.vault, self.linker, self.lex, self.keys, self.wait)
        self.eraser = BoxEraser(self.vault, self.linker, self.keys)

    def _now(self, now):
        """この箱の「今」。タイマーがつながっていれば、タイマーから。

        タイマーで数えると、待ちは「積み上がった経過」になる。系が止まっている間は
        進まないので、**待つべき時間を実際に待ったのか**を数えることになる(機械の
        時刻で数えるのとは意味が違う)。
        """
        if self.timer is None:
            if now is None:
                raise ValueError("時刻を渡すか、タイマーをつなぐ")
            return now
        if now is not None:
            raise ValueError("タイマーをつないだ箱では、時刻を渡せない")
        return self.timer.read()

    def _check_key(self):
        """鍵が、この箱に記録されている照合値と合うかを見る。

        合わないまま使うと黙って壊れる("blind" の箱では検索は通って開封だけ None が
        返り、理由が分からない)。だから開いた時点で止める。意図して入れ替えるときは
        rekey() を通す——そちらは古い鍵で開いてから呼ぶ。
        """
        if self.keys.master_key is None:
            return                      # 鍵を使わない窓口だけで開くのは普通のこと
        mine = self.keys.check_value()
        if self.vault.key_check is None:
            if not self.read_only:
                self.vault.set_key_check(mine)
                self.vault.commit()
            return
        if self.vault.key_check != mine:
            self.close()        # 開いてしまった三つの置き場を閉じてから止める
            raise ValueError(
                "master_key が、この箱に記録されている鍵と違う。"
                "取り違えたまま使うと、検索は通るのに中身だけ読めない状態になる。"
                "意図して入れ替えるなら、古い鍵で開いてから rekey(新しい鍵) を呼ぶこと。")

    def rekey(self, new_master_key: bytes) -> dict:
        """master_key を入れ替える。古い鍵で開いた状態で呼ぶ。

        戻り値: {"rewritten": 書き直したアンカーの数, "unmatched": 直せなかった item}

        "plain" の箱では、書き直すものは無い。鍵から作る探索トークン・開封トークンは
        保存しておらず、その都度計算して比べているだけなので、新しい鍵で開けばそのまま
        動く。記録するのは照合値だけ。
        "blind" の箱では、箱に保存した目隠しアンカーが古い鍵由来なので、全部書き直す。
        どの記号から作られた値かは逆算できないので、語彙表にある用途を順に当てて突き止める。
        語彙表に無い用途のアンカー(改名や削除で失われたもの)は直せないので、黙って
        捨てずに unmatched で返す。

        どちらの場合も、**それまでに発行した探索カギ・開封カギは全部効かなくなる**
        (それが入れ替えの目的)。
        """
        self.keys.require()
        if self.read_only:
            raise ValueError("読み取り専用では入れ替えられない")
        new_keys = BoxKeys(new_master_key)
        new_keys.require()
        rewritten, unmatched = 0, []

        if self.vault.anchor_placement != "plain":
            syms = [self.lex.symbol(n) for n in self.lex.names(exclude_prefix=KW_PREFIX)]
            rows = self.vault.all_anchors()
            for item_id, ia in rows:
                old = json.loads(ia)
                table = {self.keys.derive(b"anchor", item_id, sy.encode()).hex()[:16]: sy
                         for sy in syms}
                fixed, lost = [], False
                for stored_sym, at in old:
                    sy = table.get(stored_sym)
                    if sy is None:
                        fixed.append((stored_sym, at))     # 直せない。そのまま残す
                        lost = True
                        continue
                    fixed.append((new_keys.derive(b"anchor", item_id, sy.encode()).hex()[:16], at))
                    rewritten += 1
                if lost:
                    unmatched.append(item_id.hex())
                self.vault.set_anchors(item_id, fixed)
            self.vault.commit()

        self.keys = new_keys
        self._rebuild_routes()
        self.vault.set_key_check(new_keys.check_value())
        self.vault.commit()
        return {"rewritten": rewritten, "unmatched": unmatched}

    @property
    def master_key(self):
        return self.keys.master_key

    def close(self):
        self.vault.close()
        self.linker.close()

    @property
    def shared_keyword_symbols(self):
        return self.linker.shared_keyword_symbols

    # --- 各ルートへの取り次ぎ(全部入りの窓口として、今まで通りに呼べる) ---
    def register_purpose(self, name): return self.purposes.register(name)

    def rename_purpose(self, old_name, new_name): return self.purposes.rename(old_name, new_name)

    def issue_search_key(self, purpose): return self.key_issuer.issue(purpose)

    def put(self, value, purpose, keywords=(), now=None):
        """全部入りの窓口なので、取り込んだ上で開封カギの発行まで行う(戻り値は開封カギ)。
        取り込みだけを分けたい時は、store.writer.put(...) を使う(item_id が返る)。"""
        self.keys.require()        # 受け取り証を出せないなら、書く前に止める
        item_id_hex = self.writer.put(value, purpose, keywords, self._now(now))
        return self.reader.issue_open_key(item_id_hex, purpose)

    def search(self, keyword, search_key, now=None):
        return self.reader.search(keyword, search_key, self._now(now))

    def open(self, open_key, now=None): return self.reader.open(open_key, self._now(now))

    def update(self, open_key, value, now=None):
        return self.reader.update(open_key, value, self._now(now))

    def delete(self, open_key): return self.eraser.delete(open_key)

    def narrow(self, item_id_hex, purpose): return self.consent.narrow(item_id_hex, purpose)

    def widen(self, item_id_hex, purpose, now=None, side="both"):
        return self.grant.widen(item_id_hex, purpose, self._now(now), side)

    def shuffle(self): self.vault.shuffle()

    def compact(self): self.vault.compact()
