"""三つの置き場を、通信の先に置けるようにする(1行1件のJSON をソケットに載せる)。

取り込み専用プロセス(writer_service.py)と同じ形。置き場1つにつきサーバー1つを立て、
使う側は RemoteVault / RemoteLinker / RemoteLexicon を、手元の置き場の代わりに渡す。
窓口から見た手順は同じなので、窓口の側は手元か通信の先かを気にしない。

**認証は無い。** 取り込み専用プロセスと同じく、届く者は使える。制御は物理側で掛ける前提
(届く範囲を絞る)。これは選んだ上での性質であって、足し忘れではない。

**中身は平文で流れる。** こちら側で包む仕組みは持たない。箱を通信に出せば断片の値が、
糸を通信に出せば束ね直す手がかりが、そのまま線の上を通る。TLS やトンネルを挟むかどうかは
運用する側が決めること——この作りは何も暗号化しない。

サーバーが受け付けるのは、その置き場の手順だけ(下の VERBS)。それ以外の名前は拒む。
内側(sqlite の接続や語彙表の辞書)に手を伸ばす手段は、線の上に出していない。
"""

import json
import socket
import socketserver
import threading

# 置き場ごとに、線の上に出す手順。ここに無い名前は受け付けない。
VERBS = {
    "vault": ("put", "get", "salt", "set_value", "set_anchors", "delete",
              "shuffle", "compact", "counts", "all_anchors",
              "mark_pending", "clear_pending", "pending_rows",
              "set_key_check", "commit"),
    "linker": ("next_seq", "add", "rows", "rows_for_item", "set_anchors",
               "delete_item", "all_rows", "delete_row",
               "set_search_salt", "search_salt", "commit"),
    "lexicon": ("symbol", "names", "rename", "name"),
}

# 窓口が手順とは別に読む設定。接続したときに一度だけまとめて渡す。
SETTINGS = {
    "vault": ("anchor_placement", "sub_slot_size", "sub_slots_per_box",
              "sub_payload_max", "record_intent", "key_check", "read_only"),
    "linker": ("shared_keyword_symbols", "read_only"),
    "lexicon": ("read_only",),
}

SETTINGS_VERB = "__settings__"


# --- bytes と tuple を JSON に通す -------------------------------------------
# アンカーは (記号, 時刻) のタプルの並びで、手元の置き場はタプルで返す。JSON は
# タプルを配列にしてしまうので、印を付けて元の形に戻す——手元と通信の先で、
# 窓口が受け取る形が変わらないようにするため。

def _enc(x):
    if isinstance(x, bytes):
        return {"__b": x.hex()}
    if isinstance(x, tuple):
        return {"__t": [_enc(v) for v in x]}
    if isinstance(x, list):
        return [_enc(v) for v in x]
    if isinstance(x, dict):
        return {k: _enc(v) for k, v in x.items()}
    return x


def _dec(x):
    if isinstance(x, dict):
        if "__b" in x and len(x) == 1:
            return bytes.fromhex(x["__b"])
        if "__t" in x and len(x) == 1:
            return tuple(_dec(v) for v in x["__t"])
        return {k: _dec(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_dec(v) for v in x]
    return x


# --- サーバー側 ---------------------------------------------------------------

def handle_line(place, kind: str, line: str) -> str:
    """1行を受けて1行返す。例外は呼び出し側に文字列で返す(プロセスは落とさない)。"""
    try:
        req = json.loads(line)
        verb = req.get("verb")
        if verb == SETTINGS_VERB:
            return json.dumps({"ok": {k: _enc(getattr(place, k, None))
                                     for k in SETTINGS[kind]}}, ensure_ascii=False)
        if verb not in VERBS[kind]:
            return json.dumps({"err": f"{kind} にその手順は無い: {verb!r}"}, ensure_ascii=False)
        args = _dec(req.get("args", []))
        kwargs = _dec(req.get("kwargs", {}))
        out = getattr(place, verb)(*args, **kwargs)
        if hasattr(out, "__next__"):          # rows / rows_for_item はジェネレータ
            out = list(out)
        return json.dumps({"ok": _enc(out)}, ensure_ascii=False)
    except Exception as e:                    # noqa: BLE001 - 相手に返して続ける
        return json.dumps({"err": f"{type(e).__name__}: {e}"}, ensure_ascii=False)


def serve(place, kind: str, rfile, wfile, lock=None) -> None:
    """1本のつながりを、閉じられるまで相手する。

    lock を渡すと、1件ずつ順番に通す。置き場は sqlite の接続1つなので、
    つながりが複数あっても同時には触らせない。
    """
    try:
        for line in rfile:
            line = line.strip()
            if not line:
                continue
            if lock is None:
                out = handle_line(place, kind, line)
            else:
                with lock:
                    out = handle_line(place, kind, line)
            wfile.write((out + "\n").encode("utf-8"))
            wfile.flush()
    except (ConnectionError, BrokenPipeError):
        # 相手が待ちきれずに消えることはある(長い手順で起きる)。騒がずに終う。
        # 手順そのものは、既に走り終わっているかもしれない——そこは相手に判らない。
        return


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        serve(self.server.place, self.server.kind, self.rfile, self.wfile,
              lock=self.server.lock)


class PlaceServer(socketserver.ThreadingTCPServer):
    """置き場1つを、ソケットの先に置く。

    つながりごとに別のスレッドで相手をするが、**置き場に触るのは1件ずつ**(lock で
    順番に通す)。sqlite の接続はスレッドに縛られているので、置き場は shared=True で
    開いたものを渡すこと(BoxVault / BoxLinker の shared 引数)。
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, place, kind: str, host="127.0.0.1", port=0):
        if kind not in VERBS:
            raise ValueError(f'kind は "vault" / "linker" / "lexicon": {kind!r}')
        super().__init__((host, port), _Handler)
        self.place = place
        self.kind = kind
        self.lock = threading.Lock()

    @property
    def address(self):
        return self.server_address


# --- 使う側 -------------------------------------------------------------------

class RemotePlace:
    """通信の先にある置き場。手元の置き場と同じ手順を見せる。

    手順は呼ばれたときに1往復する。設定(寸法など)は接続時に一度だけ取って持つ。
    """

    kind = None

    def __init__(self, host, port, timeout=30.0):
        self.host, self.port = host, port
        self.timeout = timeout
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.rfile = self.sock.makefile("rb")
        self.wfile = self.sock.makefile("wb")
        self.calls = 0                       # 往復の回数(測るため)
        self.dead = None                     # 使えなくなった理由(使えるうちは None)
        for k, v in self._call(SETTINGS_VERB).items():
            setattr(self, k, v)

    def _call(self, verb, *args, **kwargs):
        if self.dead:
            raise ConnectionError(
                f"{self.kind} の置き場とのつながりは、もう使えない: {self.dead}")
        self.calls += 1
        req = {"verb": verb, "args": _enc(list(args)), "kwargs": _enc(kwargs)}
        try:
            self.wfile.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()
            line = self.rfile.readline()
        except (TimeoutError, socket.timeout, OSError) as e:
            # 待ち時間切れの後は、このつながりを使い回せない——遅れて届いた答えを、
            # 次の呼び出しの答えとして読んでしまうため。印を付けて、以後は断る。
            self.dead = (f"{verb} が {self.timeout} 秒で待ち時間切れになった"
                         f"({type(e).__name__})。向こう側ではまだ走っているかもしれない。"
                         "繋ぎ直すこと。長くかかる手順(compact など)には "
                         "timeout を長く取るか set_timeout() を使う")
            raise ConnectionError(f"{self.kind} の置き場: {self.dead}") from e
        if not line:
            self.dead = "相手が切った"
            raise ConnectionError(f"{self.kind} の置き場との通信が切れた")
        res = json.loads(line.decode("utf-8"))
        if "err" in res:
            raise RuntimeError(f"{self.kind} の置き場: {res['err']}")
        return _dec(res["ok"])

    def set_timeout(self, seconds):
        """待ち時間を変える。compact のように長くかかる手順の前に伸ばす。

        伸ばさずに切れると、つながりが使えなくなる(向こう側は走り続けるので、
        遅れて届く答えと、次の呼び出しの答えが入れ替わってしまうため)。
        """
        self.timeout = seconds
        self.sock.settimeout(seconds)

    def __getattr__(self, name):
        if name in VERBS[type(self).kind]:
            def call(*args, **kwargs):
                return self._call(name, *args, **kwargs)
            return call
        raise AttributeError(
            f"{type(self).__name__} に {name!r} は無い"
            f"(線の上に出しているのは {type(self).kind} の手順だけ)")

    def close(self):
        try:
            self.rfile.close()
            self.wfile.close()
            self.sock.close()
        except OSError:
            pass


class RemoteVault(RemotePlace):
    kind = "vault"

    def set_key_check(self, value: str) -> None:
        """鍵の照合値を記録し、手元に持っている設定も合わせる。

        設定は接続したときに一度取るだけなので、変えたらここで更新しないと、
        同じつながりの中で古い値を見続けることになる。"""
        self._call("set_key_check", value)
        self.key_check = value


class RemoteLinker(RemotePlace):
    kind = "linker"


class RemoteLexicon(RemotePlace):
    kind = "lexicon"


REMOTE = {"vault": RemoteVault, "linker": RemoteLinker, "lexicon": RemoteLexicon}


def main(argv=None):
    """置き場を1つ、ソケットの先に立てる。

      python3 -m natto_core.place_service --kind vault --path boxes.db --port 9001
    """
    import argparse
    from .boxplus import BoxLinker, BoxVault
    from .core import Lexicon

    ap = argparse.ArgumentParser(description="置き場を1つ、通信の先に立てる")
    ap.add_argument("--kind", required=True, choices=sorted(VERBS))
    ap.add_argument("--path", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--read-only", action="store_true")
    ap.add_argument("--sub-slot-size", type=int)
    ap.add_argument("--sub-slots-per-box", type=int)
    a = ap.parse_args(argv)

    if a.kind == "vault":
        place = BoxVault(a.path, a.sub_slot_size, a.sub_slots_per_box,
                         read_only=a.read_only, shared=True)
    elif a.kind == "linker":
        place = BoxLinker(a.path, read_only=a.read_only, shared=True)
    else:
        place = Lexicon(a.path, read_only=a.read_only)

    server = PlaceServer(place, a.kind, a.host, a.port)
    host, port = server.address
    print(f"{a.kind} を {host}:{port} で待ち受け中(認証なし・平文)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        place.close() if hasattr(place, "close") else None


if __name__ == "__main__":
    main()
