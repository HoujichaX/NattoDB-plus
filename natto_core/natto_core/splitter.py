"""意味の断絶を、自動で作り出す側。種類ごとの割り方と、取り込みの入り口。

NattoDB+ の守りは、断片が1つ1つでは意味を持たないことの上に乗っている(港区 / 1-2-3、
田中 / 太郎、090 / 1111 / 2222)。しかしこれまで、その割り方は呼び出し側の心がけでしかなく、
1区画に意味のある単位をそのまま入れても、何も起きなかった。ここを規律から構造に変える。

  SplitRules  種類ごとの割り方。規則の無い種類は、そもそも取り込めない。
  BoxIngest   取り込みの入り口。ingest(種類, 値) しか無く、**そのまま保管する動詞が無い**。
              入り口から保管までの道は、必ず割る処理を通る一本だけ。

持ち出し用の媒体(USBなど)に載るのはこの層と、規則そのもの。秘密は載らない
(BoxWriter が master_key を持たないため)。抜けば、割り方の知識ごと居なくなる。

正直に書く:
  - 同じプロセスの中では、BoxIngest が抱えている BoxWriter に手が届く
    (ingest.writer.put(...) で、割らずに書けてしまう)。これを本当に塞ぐには、
    取り込みを別のプロセスに分けるしかない(writer_service.py)。
  - 「割れた破片が、本当に意味を持たないか」は機械には判らない。ここで確かめられるのは
    「2つ以上に割れたか」「区画に入る大きさか」までで、割り方そのものの妥当性は、規則を
    書く人(プロ)の判断に残る。
"""
import re


class SplitRules:
    """種類ごとの割り方。

    規則は3つの形で書ける:
      文字列        区切り文字。"090-1111-2222" を "-" で割る
      "re:..."      正規表現。見つかった部分を順に取り出す
                    (例 r"re:[^0-9]+|[0-9][0-9-]*" で "港区1-2-3" → 港区 / 1-2-3)
      呼べるもの    関数。値を渡すと、断片の並びを返す

    規則の無い種類は取り込めない(勝手に「そのまま入れる」ことはしない)。
    """

    def __init__(self, rules=None):
        self.rules = {}
        for kind, rule in (rules or {}).items():
            self.register(kind, rule)

    def register(self, kind: str, rule) -> None:
        if not (isinstance(rule, str) or callable(rule)):
            raise ValueError("規則は、区切り文字・\"re:...\"・呼べるもの のどれか")
        self.rules[kind] = rule

    def kinds(self):
        return sorted(self.rules)

    def split(self, kind: str, value: str):
        """種類の規則に従って割る。2つ以上に割れなければエラー(意味を断絶できていない)。"""
        if kind not in self.rules:
            raise ValueError(
                f"割り方の規則が無い種類: {kind}(規則の無いものは取り込めない。"
                f"登録済み: {self.kinds()})")
        rule = self.rules[kind]
        if callable(rule):
            parts = list(rule(value))
        elif rule.startswith("re:"):
            parts = re.findall(rule[3:], value)
        else:
            parts = value.split(rule)
        parts = [p.strip() for p in parts]
        parts = [p for p in parts if p]
        if len(parts) < 2:
            raise ValueError(
                f"2つ以上に割れなかった: {kind} → {parts}。"
                f"意味を断絶できていないので、そのままでは入れられない")
        return parts


class BoxIngest:
    """取り込みの入り口。ingest(種類, 値) だけを持ち、そのまま保管する動詞は持たない。

    値を規則で割り、断片を1つずつ別々のアイテムとして入れる。戻り値は item_id の並び
    (開封カギは作れない。要るなら読み出し側に発行してもらう)。
    """

    def __init__(self, writer, rules: SplitRules):
        self.writer = writer
        self.rules = rules

    def ingest(self, kind: str, value: str, purpose: str, keywords=(),
               keyword_kind: str = None, now=None):
        """値を割って入れる。

        keyword_kind を渡すと、キーワードもその規則で割ってから付ける
        (「田中太郎」→ 田中 / 太郎)。渡さない場合、キーワードは受け取ったまま使うので、
        その断絶は呼ぶ側の判断に残る。
        """
        if now is None:
            raise ValueError("時刻を渡すこと")
        parts = self.rules.split(kind, value)

        tags = []
        for kw in keywords:
            tags.extend(self.rules.split(keyword_kind, kw) if keyword_kind else [kw])

        return [self.writer.put(p.encode(), purpose, tags, now=now) for p in parts]
