"""NattoDB(用途の糸・マップ)を、好きな人数で動かして確かめる。

使い方:  python3 tests/scale_check.py --people 250 [--seed 1] [--daily-cap 10]
         終了コード 0 = 全部通った / 1 = どれかが外れた / 2 = 引数が使えない(人数が4未満など)

人数を変える仕組み: make_people_n(n, seed) は、モデルE の100人の組を、seed を変えて必要なだけ重ねて、n 人にする。
最初の組(seed)は、元の ref のまま(n=100 なら make_people_e(seed) と同一)。2組目以降は、ref に "s{k}-" を付ける。
合成データなので、組どうしで値(ユーザーIDなど)が重なる。現実の n 人より、重なりが多い。
make_company_n(n, seed) は、同じ重ね方で、test_company100.py の「会社」モデル(模型A)を n 人にする。

確かめること(人数 n。基準は、変えずに、どの人数にも使う):

用途の糸(本体。test_company100.py の C1〜C6 相当を、100人固定から n 人に一般化):
 T1 正しさ: 全員×全用途で、引いた結果が期待と完全一致。
 T2 実時間: 取り込み・引き出しとも、1人・1回あたり平均の時間を表示し、緩い上限(取り込み50ms/人、引き出し5ms/回)を下回る。
 T3 撤回: 先頭 k = min(10, max(1, n//10)) 人の「年賀状」を撤回すると、その人たちだけ空になり、他は変わらない。
 T4 再開: 保管庫を閉じて開き直しても、結果は全く同じ。
 T5 ファイルに名前が出ない: 保管庫・対応表のファイルに、用途名が出てこない(社員番号は対応表にだけ出る。仕様通り)。
 T6 付け足しの待ち: 新しい用途を全員に付け足すと、待ち時間の前は全員空、後は全員に効く。
 T7 大きさ: 保管庫・対応表ファイルの大きさを表示する(合否なし)。

マップ:
 S1 正しさ: 全員、マップで組み立てた値が正解と一致する(大きなデータはバイト単位)。
 S2 数: 全員、マップの項目数 = その人のアイテム数(断片を含む)。合計 = 保管庫の行数。
 S3 実時間: マップの作成・使用とも、1人あたり平均1秒未満。(数字はそのまま表示)
 S4 出口(仮想時計): 全員を続けて使った待ちの合計 = 各人の(アイテム数 × 0.2秒 + 大きなデータのバイト数 / 1,000,000)の合計。
 S5 1日の上限: daily_cap=c で全員を使うと、最後の ready_at は ceil(n/c)-1 日目以降。
 S6 古い記録(先頭の k = min(10, n//4) 人は全用途を撤回、次の k 人は先頭12用途を撤回、そのあとで古いマップを使う):
    a 落ちない。 b 人ごとに missing = 古い項目数 - 新しい項目数。 c 新しいマップの項目数 = 撤回後の対応表の行数。
    d 全用途を撤回した人には、新しいマップを作れない(KeyError)。
 S7 大きさ: ファイルの大きさを表示する(合否なし)。

箱方式(BoxStore。人物モデルの各欄をそのまま断片として入れる。基準は走らせる前に固定する):
 H1 正しさ: 全員×全断片で、検索→開封した結果が、入れた断片と完全一致(並び順も)。
 H2 実時間: 取り込み1人あたり平均が200ms未満、検索+開封1人あたり平均が50ms未満。
 H3 撤回: 先頭 k = min(10, max(1, n//10)) 人の用途を外すと、その人たちだけ検索が空になり、
    他の人は変わらない。
 H4 再開: 三つの置き場を閉じて開き直しても、結果は全く同じ。
 H5 ファイルに名前が出ない: 箱のファイルに、用途名もキーワード名(姓)も出てこない。
    ※この書き方は誤りだった。この設計では姓そのものが断片として保管される(田中/太郎を
      断片にするのと同じ)ので、姓が箱のファイルに出るのは仕様通り。盗難テストの B1 で
      一度やったのと同じ誤り。測り直した基準は H5 の行に併記する。
 H6 付け足しの待ち: H3 で外した用途を付け直すと、待ちの前は空、待ちの後は効く。
 H7 最適化ナシ: shared_keyword_symbols=False でも H1 と同じ結果になり、かつ糸の中に
    2行以上を束ねる記号が1つも無い。
 H8 大きさ: 三つの置き場の大きさと、断片の最大バイト数を表示する(合否なし)。
"""
import argparse
import contextlib
import math
import os
import shutil
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from natto_core import Natto, MapStore, MapIssuer, MapReader, WAIT   # noqa: E402
from natto_core import BoxStore, generate_master_key   # noqa: E402
from natto_core.boxplus import size_for   # noqa: E402
from natto_core.models import NEED_E, BLOB_KINDS_E, template_from_need, NAME, ADDR, TEL, BIRTH, BANK  # noqa: E402
from natto_core.persona import Persona   # noqa: E402
from test_blob import make_people_e   # noqa: E402
from test_modelC import as_list   # noqa: E402
import test_company100 as company   # noqa: E402

T0 = 9_000_000
TEMPLATE = template_from_need(NEED_E)
GROUPS = {"氏名": NAME, "住所": ADDR, "電話": TEL, "誕生日": BIRTH, "口座": BANK}
MIN_PEOPLE = 4


def make_people_n(n, seed=1):
    """n 人分の {ref: {種類: 値}}。n は1以上。同じ (n, seed) なら同じ結果。"""
    if not isinstance(n, int) or n < 1:
        raise ValueError("人数は1以上の整数")
    people, k = {}, 0
    while len(people) < n:
        for r, b in make_people_e(seed=seed + k).items():
            if len(people) == n:
                break
            people[r if k == 0 else f"s{k}-{r}"] = b
        k += 1
    return people


def make_company_n(n, seed=1):
    """n 人分の {ref: {種類: 値}}(test_company100.py の「会社」モデル)。make_people_n と同じ重ね方。"""
    if not isinstance(n, int) or n < 1:
        raise ValueError("人数は1以上の整数")
    people, k = {}, 0
    while len(people) < n:
        for r, b in company.make_people(seed=seed + k).items():
            if len(people) == n:
                break
            people[r if k == 0 else f"s{k}-{r}"] = b
        k += 1
    return people


def _size(p):
    if os.path.isdir(p):
        return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs)
    return os.path.getsize(p)


def _cell(v):
    return v if isinstance(v, bytes) else str(v)


def _flat_truth(b):
    return sorted((k, _cell(v)) for k, vs in b.items() for v in as_list(vs))


def _flat_result(res):
    out = [(k, _cell(v)) for g in res.groups.values() for inst in g for k, v in inst.items()]
    for k, vs in res.singles.items():
        out += [(k, _cell(v)) for v in (vs if isinstance(vs, list) else [vs])]
    return sorted(out)


def check_core(n, seed=1):
    """用途の糸(本体)側を、n 人で確かめる。test_company100.py の C1・C3〜C6 相当を一般化したもの。
    [(名前, 通ったか, 説明), ...] を返す。T7 は通ったか=None。"""
    out = []
    root = tempfile.mkdtemp()
    nat = None
    try:
        people = make_company_n(n, seed)
        nat = Natto(root)
        t = time.perf_counter()
        for r, b in people.items():
            nat.put(r, b, company.TEMPLATE, company.T0)
        t_put = (time.perf_counter() - t) / n

        def expected(ref, purpose):
            return {k: people[ref][k] for k in company.NEED[purpose] if k in people[ref]}

        def mismatches(skip=()):
            bad = []
            for r in people:
                for pu in company.NEED:
                    if (r, pu) in skip:
                        continue
                    got = {k: v[0] for k, v in nat.pull(r, pu, company.T0).items()}
                    if got != expected(r, pu):
                        bad.append((r, pu))
            return bad

        bad = mismatches()
        out.append(("T1 正しさ", not bad, f"不一致 {len(bad)}件(延べ {n * len(company.NEED)}件中)"))

        t = time.perf_counter()
        n_pulls = 0
        for r in people:
            for pu in company.NEED:
                nat.pull(r, pu, company.T0)
                n_pulls += 1
        t_pull = (time.perf_counter() - t) / n_pulls
        out.append(("T2 実時間", t_put < 0.05 and t_pull < 0.005,
                    f"取り込み {t_put * 1000:.3f}ms/人、引き出し {t_pull * 1000:.3f}ms/回"))

        k = min(10, max(1, n // 10))
        refs = list(people)[:k]
        for r in refs:
            nat.revoke(r, "年賀状")
        skip = {(r, "年賀状") for r in refs}
        bad2 = mismatches(skip=skip)
        emptied = all(nat.pull(r, "年賀状", company.T0) == {} for r in refs)
        out.append(("T3 撤回", not bad2 and emptied, f"撤回 {k}人、不一致(撤回分を除く) {len(bad2)}件"))

        before = {(r, pu): {k2: v[0] for k2, v in nat.pull(r, pu, company.T0).items()}
                  for r in people for pu in company.NEED}
        nat.close()
        nat = Natto(root)
        after = {(r, pu): {k2: v[0] for k2, v in nat.pull(r, pu, company.T0).items()}
                 for r in people for pu in company.NEED}
        out.append(("T4 再開", before == after, "閉じて開き直しても結果が同じか"))

        nat.vault.db.commit()
        nat.linker.db.commit()
        with open(os.path.join(root, "vault.db"), "rb") as f:
            vault_bytes = f.read()
        with open(os.path.join(root, "linker.db"), "rb") as f:
            linker_bytes = f.read()
        no_purpose_leak = all(pu.encode() not in vault_bytes and pu.encode() not in linker_bytes
                              for pu in company.NEED)
        first_ref = next(iter(people))
        ref_in_linker_only = first_ref.encode() not in vault_bytes and first_ref.encode() in linker_bytes
        out.append(("T5 ファイルに名前が出ない", no_purpose_leak and ref_in_linker_only,
                    "用途名が無く、社員番号(ref)は対応表にだけ有るか"))

        for r in people:
            for kd in ("A", "B"):
                nat.widen(r, kd, "忘年会案内", company.T0)
        empty_before_wait = all(nat.pull(r, "忘年会案内", company.T0 + WAIT - 1) == {} for r in people)
        ok_after_wait = all(
            {k2: v[0] for k2, v in nat.pull(r, "忘年会案内", company.T0 + WAIT).items()}
            == {kd: people[r][kd] for kd in ("A", "B")} for r in people)
        out.append(("T6 付け足しの待ち", empty_before_wait and ok_after_wait,
                    f"WAIT({WAIT}秒)の前は空、後は{n}人全員に効くか"))

        out.append(("T7 大きさ(bytes)", None, ", ".join(
            f"{name} {_size(path)}" for name, path in [
                ("vault.db", os.path.join(root, "vault.db")), ("linker.db", os.path.join(root, "linker.db"))])))
    finally:
        if nat is not None:
            nat.close()
        shutil.rmtree(root, ignore_errors=True)
    return out


def check(n, seed=1, daily_cap=10):
    """[(名前, 通ったか, 説明), ...] を返す。用途の糸はcheck_core、マップはこの関数の中身。S7 は通ったか=None。"""
    out = check_core(n, seed)
    root, mdir = tempfile.mkdtemp(), tempfile.mkdtemp()
    n_core = None
    try:
        people = make_people_n(n, seed)
        n_core = Natto(root, blob_kinds=BLOB_KINDS_E)
        p = Persona(n_core, TEMPLATE)
        h = {r: p.register(b, T0) for r, b in people.items()}
        store = MapStore(os.path.join(mdir, "maps.db"))
        issuer = MapIssuer(n_core, store, GROUPS, audit_path=os.path.join(mdir, "issuer.jsonl"))
        t = time.perf_counter()
        maps = {r: issuer.make(h[r], who="system", now=T0) for r in people}
        t_make = (time.perf_counter() - t) / n

        def reader(**kw):
            return MapReader(n_core.vault, store, n_core.lex, blobs=n_core.blobs, blob_kinds=BLOB_KINDS_E,
                             bytes_per_sec=1_000_000, audit_path=os.path.join(mdir, "reader.jsonl"), **kw)
        rd = reader()
        t = time.perf_counter()
        results = {r: rd.use(maps[r], who="mgr") for r in people}
        t_use = (time.perf_counter() - t) / n
        bad = [r for r in people if _flat_result(results[r]) != _flat_truth(people[r])]
        out.append(("S1 正しさ", not bad, f"不一致 {len(bad)}/{n}人、missing合計 {sum(r.missing for r in results.values())}"))
        n_items = {r: sum(len(as_list(v)) for v in people[r].values()) for r in people}
        with contextlib.closing(sqlite3.connect(os.path.join(root, "vault.db"))) as c:
            n_vault = c.execute("SELECT count(*) FROM items").fetchone()[0]
        total = sum(n_items.values())
        out.append(("S2 数", all(results[r].n == n_items[r] for r in people) and total == n_vault,
                    f"合計 {total}件、保管庫 {n_vault}行"))
        out.append(("S3 実時間", t_make < 1 and t_use < 1,
                    f"作成 {t_make * 1000:.2f}ms/人、使用 {t_use * 1000:.2f}ms/人"))
        exp = sum(0.2 * n_items[r] + sum(len(v) for k, v in people[r].items() if k in BLOB_KINDS_E) / 1_000_000
                  for r in people)
        out.append(("S4 出口の待ち", abs(rd.exit.clock - exp) < 1e-6 * max(exp, 1),
                    f"合計 {rd.exit.clock:.2f}秒、計算 {exp:.2f}秒"))
        rd2 = reader(daily_cap=daily_cap)
        last = None
        for r in people:
            last = rd2.use(maps[r], who="mgr")
        need = math.ceil(n / daily_cap) - 1
        day = last.ready_at / 86400
        out.append(("S5 1日の上限", day >= need, f"cap={daily_cap}、最後は {day:.2f}日目(基準 {need}日目以降)"))
        # S6
        k = min(10, n // 4)
        pl = list(people)
        va, vb = pl[:k], pl[k:2 * k]
        victims = va + vb
        for r in va:
            for pu in NEED_E:
                p.revoke(h[r], pu, erase=True)
        for r in vb:
            for pu in list(NEED_E)[:12]:
                p.revoke(h[r], pu, erase=True)
        rows_now = {r: len(list(n_core.linker.rows(h[r]))) for r in victims}
        old_n = {r: results[r].n for r in victims}
        rd3, miss, crashed = reader(), {}, False
        try:
            for r in victims:
                miss[r] = rd3.use(maps[r], who="mgr").missing
        except Exception as e:      # noqa: BLE001 - 落ちたことを、結果に出す
            crashed = repr(e)
        new_n, keyerr = {}, 0
        for r in victims:
            try:
                new_n[r] = len(store.get(issuer.make(h[r], who="system", now=T0 + 1))[2])
            except KeyError:
                new_n[r], keyerr = 0, keyerr + 1
        removed = sum(old_n[r] - new_n[r] for r in victims)
        out.append(("S6a 古いマップを使っても落ちない", not crashed, f"{crashed or '落ちない'}、撤回 {len(victims)}人"))
        out.append(("S6b missing = 古い - 新しい", not crashed and all(miss[r] == old_n[r] - new_n[r] for r in victims),
                    f"消えた {removed}件、missing合計 {sum(miss.values())}"))
        out.append(("S6c 新しいマップ = 対応表の行", all(new_n[r] == rows_now[r] for r in victims), ""))
        out.append(("S6d 全撤回の人は作れない", keyerr == len(va), f"{keyerr}/{len(va)}人が KeyError"))
        out.append(("S7 大きさ(bytes)", None, ", ".join(
            f"{name} {_size(path)}" for name, path in [
                ("maps.db", os.path.join(mdir, "maps.db")), ("vault.db", os.path.join(root, "vault.db")),
                ("linker.db", os.path.join(root, "linker.db")), ("blobs", os.path.join(root, "blobs"))])))
        store.close()
    finally:
        if n_core is not None:
            n_core.close()
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(mdir, ignore_errors=True)
    out.extend(check_box(n, seed))
    return out


def _box_fragments(people):
    """人物モデルの各欄を、断片の並びにする(大きなデータは箱に入らないので外す)。
    返すのは {ref: [(欄の名前, 断片のbytes), ...]}。並び順は欄の順のまま。"""
    out = {}
    for ref, body in people.items():
        frags = []
        for k, v in body.items():
            if k in BLOB_KINDS_E:
                continue
            for one in (v if isinstance(v, list) else [v]):
                if isinstance(one, bytes):
                    continue
                frags.append((k, str(one).encode("utf-8")))
        out[ref] = frags
    return out


def check_box(n, seed=1):
    """箱方式(BoxStore)を n 人で確かめる。[(名前, 通ったか, 説明), ...] を返す。"""
    out = []
    people = make_people_n(n, seed)
    frags = _box_fragments(people)
    surname = {ref: body["N1"] for ref, body in people.items()}   # キーワードは姓
    all_frags = [v for fs in frags.values() for _, v in fs]
    widest = max(len(v) for v in all_frags)
    mk = generate_master_key()
    PURPOSE = "名簿"

    def fill(root, shared):
        st = BoxStore(root, master_key=mk,
                      sub_slot_size=size_for(all_frags),      # 全部入る一番小さい区画
                      sub_slots_per_box=12,
                      shared_keyword_symbols=shared)
        st.register_purpose(PURPOSE)
        keys = {}
        t = time.perf_counter()
        for ref, fs in frags.items():
            keys[ref] = [st.put(v, PURPOSE, [surname[ref]], now=T0) for _, v in fs]
        return st, keys, (time.perf_counter() - t) / n

    def read_all(st, sk, now=None):
        """姓で引いて、開けた中身を返す。"""
        got = {}
        for ref in frags:
            vals = []
            for item_hex in st.search(surname[ref], sk, now=now or T0):
                vals.append(st.open(st.reader.issue_open_key(item_hex, PURPOSE),
                                    now=now or T0))
            got[ref] = vals
        return got

    def read_ids(st, sk, now=None):
        """姓で引いて、出てきた item_id の集合を返す(同じ値を持つ別人と混ざらないため)。"""
        return {ref: set(st.search(surname[ref], sk, now=now or T0)) for ref in frags}

    def own_ids(keys, ref):
        return {k.split(":")[2] for k in keys[ref]}

    def want_of(ref):
        """同じ姓の人が複数いれば、その全員分が引っかかる(記号は姓ごとなので)。"""
        same = [r for r in frags if surname[r] == surname[ref]]
        return [v for r in same for _, v in frags[r]]

    root = tempfile.mkdtemp()
    st = None
    try:
        st, keys, t_put = fill(root, shared=True)
        sk = st.issue_search_key(PURPOSE)
        t = time.perf_counter()
        got = read_all(st, sk)
        t_read = (time.perf_counter() - t) / n
        bad = [r for r in frags if sorted(got[r]) != sorted(want_of(r))]
        out.append(("H1 正しさ", not bad,
                    f"不一致 {len(bad)}/{n}人、断片 {sum(len(f) for f in frags.values())}件"))
        n_hit = sum(len(v) for v in got.values()) / n       # 1人の検索で出てくる件数
        out.append(("H2 実時間", t_put < 0.2 and t_read < 0.05,
                    f"取り込み {t_put*1000:.1f}ms/人、検索+開封 {t_read*1000:.1f}ms/人 "
                    f"(1回で {n_hit:.0f}件 = {t_read/max(n_hit,1)*1000:.3f}ms/件)"))

        k = min(10, max(1, n // 10))
        victims = list(frags)[:k]
        others = [r for r in frags if r not in victims]
        for ref in victims:
            for key in keys[ref]:
                st.narrow(key.split(":")[2], PURPOSE)
        after = read_ids(st, sk)
        # 同姓の別人が同じ値を持つので、値ではなく item_id で見る
        gone = all(not (own_ids(keys, r) & after[r]) for r in victims)
        kept = all(own_ids(keys, r) <= after[r] for r in others)
        out.append((f"H3 撤回({k}人)", gone and kept,
                    f"外した人のitemが出てこない: {gone}、他の人がそのまま: {kept}"))

        st.close()
        st = BoxStore(root, master_key=mk)          # 寸法も設定もファイルが覚えている
        sk2 = st.issue_search_key(PURPOSE)
        again = read_ids(st, sk2)
        out.append(("H4 再開", again == after, ""))

        with open(os.path.join(root, "boxes.db"), "rb") as f:
            raw = f.read()
        kw_syms = [sym for (sym,) in st.linker.db.execute("SELECT DISTINCT kw_sym FROM links")]
        purpose_leaked = PURPOSE.encode("utf-8") in raw
        sym_leaked = sum(1 for sym in kw_syms if sym.encode("utf-8") in raw)
        sur_in_box = sum(1 for nm in {surname[r] for r in frags} if nm.encode("utf-8") in raw)
        out.append(("H5 箱に用途名・糸の記号が出ない", not purpose_leaked and sym_leaked == 0,
                    f"用途名 {'出る' if purpose_leaked else '出ない'}、"
                    f"糸の記号 {sym_leaked}/{len(kw_syms)}個、"
                    f"姓 {sur_in_box}種類(断片そのものなので出るのが仕様)"))

        for ref in victims:
            for key in keys[ref]:
                st.widen(key.split(":")[2], PURPOSE, now=T0)
        before_wait = read_ids(st, sk2)
        still_empty = all(not (own_ids(keys, r) & before_wait[r]) for r in victims)
        sk3 = st.issue_search_key(PURPOSE)
        later = read_ids(st, sk3, now=T0 + WAIT + 1)
        back = sum(1 for r in victims if own_ids(keys, r) <= later[r])
        out.append(("H6 付け足しの待ち", still_empty and back == len(victims),
                    f"待ちの前は出てこない: {still_empty}、待ちの後に戻った人 {back}/{k}"))
        sizes = ", ".join(f"{nm} {_size(os.path.join(root, nm))}"
                          for nm in ("boxes.db", "linker.db", "lexicon.json"))
        st.close()
        st = None
    finally:
        if st is not None:
            st.close()
        shutil.rmtree(root, ignore_errors=True)

    root2 = tempfile.mkdtemp()
    st2 = None
    try:
        st2, _, _ = fill(root2, shared=False)
        sk = st2.issue_search_key(PURPOSE)
        got = read_all(st2, sk)
        same = all(sorted(got[r]) == sorted(want_of(r)) for r in frags)
        rows = st2.linker.db.execute(
            "SELECT COUNT(*) FROM (SELECT kw_sym FROM links GROUP BY kw_sym HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        out.append(("H7 最適化ナシ", same and rows == 0,
                    f"結果が同じ: {same}、2行以上を束ねる記号 {rows}個"))
    finally:
        if st2 is not None:
            st2.close()
        shutil.rmtree(root2, ignore_errors=True)

    out.append(("H8 大きさ(bytes)", None, f"{sizes}、断片の最大 {widest}バイト"))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="マップを、好きな人数で確かめる")
    ap.add_argument("--people", type=int, required=True, help=f"人数({MIN_PEOPLE}以上)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--daily-cap", type=int, default=10)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    if a.people < MIN_PEOPLE or a.daily_cap < 1:
        print(f"人数は{MIN_PEOPLE}以上、daily-cap は1以上にしてください(S6 が、人数の1/4を使うため)", file=sys.stderr)
        return 2
    results = check(a.people, a.seed, a.daily_cap)
    for name, ok, detail in results:
        mark = "  " if ok is None else ("OK" if ok else "NG")
        print(f"[{mark}] {name}: {detail}")
    failed = [name for name, ok, _ in results if ok is False]
    print(f"{a.people}人: " + ("全部通った" if not failed else "外れた: " + ", ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
