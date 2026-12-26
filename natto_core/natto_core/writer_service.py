"""取り込みを、別のプロセスとして動かす。

同じプロセスの中では、窓口を分けても抱えている置き場に手が届く(ingest.writer.put(...) で
割らずに書けてしまう)。本当に塞ぐには、取り込みを別のプロセスに分けて、読み出し側から
置き場に手が届かないようにするしかない。これはそのための、最小の実装。

  書き込む側  このプロセスだけが、置き場を書き込みで開く。秘密は持たない
              (BoxWriter が master_key を持たないため)。割り方の規則もここに置く。
  読み出す側  置き場を読み取り専用で開く(BoxStore(..., read_only=True))。
              sqlite と語彙表の側が書き込みを拒むので、突き抜けても書けない。

やり取りは、1行1件の JSON(標準入力 → 標準出力)。**読み出しの命令は、手順として無い**。
検査して弾くのではなく、呼べるものが最初から無い。

  要求: {"ingest": {"kind":..., "value":..., "purpose":..., "keywords":[...],
                    "keyword_kind":..., "now":...}}
  応答: {"ok": true, "item_ids": [...]}  /  {"ok": false, "error": "..."}

刺さっている間だけこのプロセスが居て、抜けば書き込む手段がシステムのどこにも無くなる、
という使い方を想定している。

正直に書く:
  - やり取りに認証は無い(権限で縛らない方針のため)。このプロセスに届く者は書ける。
    制御は物理側——動かしている間だけ書ける、という形で掛ける。
  - 割る瞬間だけは、このプロセスが意味の揃った値を丸ごと持つ。そこは構造では消せない。
  - 規則をファイルから読む場合、書けるのは区切り文字と "re:..." の形だけ(JSONなので
    関数は書けない)。関数で割りたいプロで、このサービスを自分で包むことになる。
"""
import argparse
import json
import subprocess
import sys

from .boxplus import BoxLinker, BoxVault, BoxWriter
from .core import Lexicon
from .splitter import BoxIngest, SplitRules


def serve(stdin, stdout, ingest: BoxIngest) -> None:
    """1行1件の JSON を読み、取り込んで、1行1件の JSON を返す。"""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if "ingest" not in req:
                raise ValueError("この窓口が受け取れるのは ingest だけ")
            item_ids = ingest.ingest(**req["ingest"])
            res = {"ok": True, "item_ids": item_ids}
        except Exception as e:                      # 落とさずに返す(次の行も受ける)
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
        stdout.flush()


def build_ingest(boxes_path, linker_path, lexicon_path, rules) -> BoxIngest:
    # 寸法は渡さない。取り込み側が箱の寸法を決めてよいことにはしない——置き場は
    # 先に作られている前提で、無ければ BoxVault 側が「指定しろ」と言って止まる。
    writer = BoxWriter(BoxVault(boxes_path), BoxLinker(linker_path), Lexicon(lexicon_path))
    return BoxIngest(writer, rules if isinstance(rules, SplitRules) else SplitRules(rules))


class WriterClient:
    """書き込みプロセスを立ち上げて、取り込みを頼む側。

    呼べるのは ingest だけ。読み出しの命令は、やり取りの手順として存在しない。
    """

    def __init__(self, boxes_path, linker_path, lexicon_path, rules_path, python=None):
        self.proc = subprocess.Popen(
            [python or sys.executable, "-m", "natto_core.writer_service",
             "--boxes", boxes_path, "--linker", linker_path,
             "--lexicon", lexicon_path, "--rules", rules_path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")

    def ingest(self, kind, value, purpose, keywords=(), keyword_kind=None, now=None):
        """戻り値は item_id の並び。開封カギは返らない(作れないので)。"""
        req = {"ingest": {"kind": kind, "value": value, "purpose": purpose,
                          "keywords": list(keywords), "keyword_kind": keyword_kind,
                          "now": now}}
        self.proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        res = json.loads(self.proc.stdout.readline())
        if not res.get("ok"):
            raise RuntimeError(res.get("error", "取り込みに失敗"))
        return res["item_ids"]

    def close(self):
        """抜く: プロセスを閉じると、書き込む手段が無くなる。"""
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NattoDB+ の取り込みプロセス(書き込み専用)")
    ap.add_argument("--boxes", required=True)
    ap.add_argument("--linker", required=True)
    ap.add_argument("--lexicon", required=True)
    ap.add_argument("--rules", required=True, help="種類ごとの割り方を書いたJSON")
    args = ap.parse_args(argv)
    with open(args.rules, encoding="utf-8") as f:
        rules = SplitRules(json.load(f))
    serve(sys.stdin, sys.stdout, build_ingest(args.boxes, args.linker, args.lexicon, rules))


if __name__ == "__main__":
    main()
