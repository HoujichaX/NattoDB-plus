"""使う人の区分(記録のための呼び名。入り口だけ)。

これは**記録に残す呼び名**であって、できることを決める仕組みではない。
どの区分で呼んでも、同じ呼び出しは同じ結果になる。誰が何をできるかは、介入ルート
(どの窓口を渡すか)で構造として分かれていて、この区分は一切関与しない。
誰がどの区分かの確認も、NattoDBの外(会社の認証)が行う。渡された区分が本物かどうかを
NattoDBは調べない。

語彙は運用主体が決める。既定は engineer・manager・staff の3つだが、これは例であって
推奨ではない。委託先・監査法人・派遣など、組織によって必要な呼び名は変わるので、
roles= に自分のリストを渡せば、そちらで検証される。検証を外したいなら roles=None。

**リスクは渡す側が引き受ける。** ここでやっているのは、記録に入る前の打ち間違い除けだけ。
以下は、この仕組みが何も保証しないこと:
  - 区分を名乗った相手が本当にその区分かは、確かめていない(外の認証の仕事)
  - 区分によって、できることは何も変わらない(窓口を渡す側が構造で決めること)
  - 自分のリストに何を入れるか、その呼び名が組織の中で何を意味するか、そこに何かを
    積み上げるか——その責任は、リストを渡す側にある
"""

ENGINEER, MANAGER, STAFF = "engineer", "manager", "staff"
ROLES = (ENGINEER, MANAGER, STAFF)      # 既定の例。推奨値ではない


def check_role(role, roles=ROLES):
    """role が None か、roles のどれかであることを確かめる。他は ValueError。

    roles=None なら検証しない(who と同じく、自由な文字列として記録する)。
    """
    if role is None or roles is None:
        return role
    if role not in roles:
        raise ValueError(
            f"区分は {tuple(roles)} のどれか(None なら記録しない): {role!r}"
            "。別の呼び名を使うなら roles= に自分のリストを渡す(検証しないなら roles=None)")
    return role


def with_role(ev, role):
    """記録の1件に、role を足す(渡されたときだけ。渡されないときは、これまでと同じ形)。"""
    return ev if role is None else {**ev, "role": role}
