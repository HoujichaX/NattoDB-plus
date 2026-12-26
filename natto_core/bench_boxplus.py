"""NattoDB+ の計測スクリプト(架空データ)。箱方式・分離やり直し版。

設計書(docs/04_NattoDB+.md)の実測セクションに対応。数字はすべてこの計測機・
架空データでのもので、実データ・実環境では測っていない。
"""
import os
import random
import sqlite3
import tempfile
import time

from natto_core.boxplus import (BoxStore,
                                generate_master_key)

# 区画の大きさに既定値は無いので、この測定で使う値をここで決める(推奨値ではない)。
SUB_SLOT_SIZE = 20
SUB_SLOTS_PER_BOX = 12
BOX_SIZE = SUB_SLOT_SIZE * SUB_SLOTS_PER_BOX
SUB_PAYLOAD_MAX = SUB_SLOT_SIZE - 1
T0 = 1_000_000.0  # 仮想時計の「今」(時刻は呼ぶ側が渡す)


def store_size(root):
    """三つの置き場を合計したファイルサイズ(箱・糸・語彙表)。"""
    return sum(os.path.getsize(os.path.join(root, f)) for f in os.listdir(root))


def naive_db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE items(id TEXT PRIMARY KEY, purpose TEXT, value BLOB)")
    db.commit()
    return db


def naive_put(db, value, purpose):
    import secrets
    token = secrets.token_hex(6)
    db.execute("INSERT INTO items VALUES(?,?,?)", (token, purpose, value))
    db.commit()
    return token


def naive_delete(db, token):
    db.execute("DELETE FROM items WHERE id=?", (token,))
    db.commit()


# --- 1a. 区画サイズ別のパディングの無駄(版2: 区画=20バイト、箱=256バイトに12個) ---
def bench_padding_waste():
    print(f"## 1a. 区画サイズ別のパディングの無駄(区画={SUB_SLOT_SIZE}バイト、"
          f"箱={BOX_SIZE}バイトに{BOX_SIZE // SUB_SLOT_SIZE}個)")
    print("| 断片サイズ(バイト) | 区画1個あたりの無駄 | 無駄の割合 |")
    print("| --- | --- | --- |")
    for size in [4, 8, 12, 16, 19]:
        waste = SUB_PAYLOAD_MAX - size
        pct = waste / SUB_SLOT_SIZE * 100
        print(f"| {size} | {waste} バイト | {pct:.1f}% |")


# --- 1b. 入れ替わりの多い使い方でのファイルサイズ推移(折衷案 vs 素朴) ---
def bench_churn(n_items=500, n_cycles=2000, frag_size=19):
    print("\n## 1b. 入れ替わりの多い使い方でのファイルサイズ推移(折衷案)")
    print(f"(架空データ: 断片サイズ{frag_size}バイト固定、{n_items}件を保持しながら{n_cycles}回 削除→追加)")

    with tempfile.TemporaryDirectory() as d:
        box_root = os.path.join(d, "box")
        naive_path = os.path.join(d, "naive.db")
        store = BoxStore(box_root, master_key=generate_master_key(),
                          sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
        store.register_purpose("P1")
        ndb = naive_db(naive_path)

        box_keys = [store.put(os.urandom(frag_size), "P1", [], now=T0) for _ in range(n_items)]
        naive_keys = [naive_put(ndb, os.urandom(frag_size), "P1") for _ in range(n_items)]

        for _ in range(n_cycles):
            i = random.randrange(n_items)
            store.delete(box_keys[i])
            box_keys[i] = store.put(os.urandom(frag_size), "P1", [], now=T0)
            naive_delete(ndb, naive_keys[i])
            naive_keys[i] = naive_put(ndb, os.urandom(frag_size), "P1")

        n_boxes = store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        store.close()
        ndb.commit()
        ndb.close()

        box_size = store_size(box_root)
        naive_size = os.path.getsize(naive_path)
        parts = ", ".join(f"{f} {os.path.getsize(os.path.join(box_root, f)):,}"
                          for f in sorted(os.listdir(box_root)))
        print(f"- BoxStore(箱に{BOX_SIZE // SUB_SLOT_SIZE}個詰める・隙間再利用) の三つの置き場の合計: "
              f"{box_size:,} バイト(箱の数: {n_boxes}; 内訳: {parts})")
        print(f"- 素朴な可変長(断片そのままの長さで保存)のファイルサイズ: {naive_size:,} バイト")


# --- 2. シャッフルのコスト ---
def bench_shuffle_cost():
    print("\n## 2. シャッフルのコスト(箱の件数別)")
    print("| アイテム件数 | 箱の数 | shuffle() の所要時間 |")
    print("| --- | --- | --- |")
    for n in [100, 1000, 5000, 20000]:
        with tempfile.TemporaryDirectory() as d:
            store = BoxStore(os.path.join(d, "box"), master_key=generate_master_key(),
                          sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
            store.register_purpose("P1")
            for i in range(n):
                store.put(f"v{i}".encode(), "P1", [], now=T0)
            n_boxes = store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
            t0 = time.monotonic()
            store.shuffle()
            dt = time.monotonic() - t0
            print(f"| {n:,} | {n_boxes:,} | {dt*1000:.1f} ms |")
            store.close()


# --- 3. コンパクションの効果とコスト ---
def bench_compact(n_items=6000, keep_ratio=0.2):
    print("\n## 3. コンパクションの効果とコスト")
    print(f"(架空データ: {n_items}件詰めた後、ランダムに{int((1-keep_ratio)*100)}%を削除してスカスカにする)")
    with tempfile.TemporaryDirectory() as d:
        store = BoxStore(os.path.join(d, "box"), master_key=generate_master_key(),
                          sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
        store.register_purpose("P1")
        keys = [store.put(f"v{i}".encode(), "P1", [], now=T0) for i in range(n_items)]
        random.shuffle(keys)
        keep = set(keys[:int(n_items * keep_ratio)])
        for k in keys:
            if k not in keep:
                store.delete(k)
        before = store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        t0 = time.monotonic()
        store.compact()
        dt = time.monotonic() - t0
        after = store.vault.db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
        print(f"- 箱の数: {before:,} → {after:,}(compact()後)")
        print(f"- compact() の所要時間: {dt*1000:.1f} ms")
        store.close()


# --- 4. 出し入れのコスト(分離後。鍵の層は持っていないので、純粋に置き場3つ分の往復) ---
def bench_access_cost(n=2000):
    print("\n## 4. 出し入れのコスト(put/search/open、1回あたり)")
    with tempfile.TemporaryDirectory() as d:
        store = BoxStore(os.path.join(d, "box"), master_key=generate_master_key(),
                          sub_slot_size=SUB_SLOT_SIZE, sub_slots_per_box=SUB_SLOTS_PER_BOX)
        store.register_purpose("P1")

        t0 = time.monotonic()
        keys = [store.put(f"v{i}".encode(), "P1", [f"kw{i}"], now=T0) for i in range(n)]
        dt_put = time.monotonic() - t0

        sk = store.issue_search_key("P1")
        t0 = time.monotonic()
        for i in range(n):
            store.search(f"kw{i}", sk, now=T0)
        dt_search = time.monotonic() - t0

        t0 = time.monotonic()
        for k in keys:
            store.open(k, now=T0)
        dt_open = time.monotonic() - t0

        store.close()
        print(f"- put() (箱へ1件+糸へ1件+HMAC): {dt_put/n*1000:.4f} ms/件 ({n}件平均)")
        print(f"- search() (探索カギの確認+糸の側のアンカー確認): {dt_search/n*1000:.4f} ms/件 ({n}件平均)")
        print(f"- open() (開封カギの確認+アンカー確認+区画読み出し): {dt_open/n*1000:.4f} ms/件 ({n}件平均)")


if __name__ == "__main__":
    bench_padding_waste()
    bench_churn()
    bench_shuffle_cost()
    bench_compact()
    bench_access_cost()
