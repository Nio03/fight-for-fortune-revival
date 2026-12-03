#!/usr/bin/env python3
"""Test for uga_server.py: two fake consoles play an online match the way the game's AS3 client does.

Requests are built exactly like the patched UgaServerHandler (carddata.patch.bin menu SWF) builds them
(URL = base + function[/gameId], form body, AS3 escape() for moves, raw JSON for playerInfo, no
Content-Type) and every response is checked against what ParseHttpResponse / FromServer /
ProcessLoginResult read (see ../docs/PROTOCOL.md).

Starts its own server on a free port; pass a port to test a running server instead:
    python test_uga_server.py [port]
"""

import http.client
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import uga_server  # noqa: E402

GAME_KEYS = {"gameId": str, "state": str, "seed": int, "lastSeed": int, "inviteTO": int, "nextmove": int,
             "lastMove": str, "move": int, "board": int, "player": int, "playerInfo": str}
KEYS_ALPHA = "abcdefghjkmnpqrstuvwxyzABCDEFGHIJKLMNPQRSTUVWXYZ0123456789"   # UgaGameData.keys


def as3_escape(s):
    safe = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789@-_.*+/")
    out = []
    for ch in s:
        if ch in safe:
            out.append(ch)
        elif ord(ch) < 256:
            out.append("%%%02X" % ord(ch))
        else:
            out.append("%%u%04X" % ord(ch))
    return "".join(out)


def check_response(text):
    """What UgaServerHandler.ParseHttpResponse requires before dispatching on 'action'."""
    assert len(text) <= 1000, f"response too long for the client ({len(text)} chars)"
    assert text[:1] == "{", "response must start with '{'"
    obj = json.loads(text)
    assert isinstance(obj.get("action"), str), obj
    assert isinstance(obj.get("serverTime"), int), obj
    return obj


def check_game(res):
    for k, v in res.items():
        if k in GAME_KEYS:
            assert isinstance(v, GAME_KEYS[k]) and not isinstance(v, bool), (k, v)
    assert 0 <= res.get("seed", 0) <= 0xFFFFFFFF and 0 <= res.get("board", 0) <= 0xFFFFFFFF
    if "playerInfo" in res:
        json.loads(res["playerInfo"])           # UpdatePlayerInfo JSON-decodes it
    if res.get("lastMove"):
        json.loads(res["lastMove"])             # SetLastMove JSON-decodes sMove
    return res


class Console:
    def __init__(self, port, npid):
        self.port, self.npid = port, npid

    def raw(self, method, path, body=""):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = body.encode()
        headers = {"Host": "unchartedfff.psv.online.scea.com", "User-Agent": "OneLoopHttp/1.0",
                   "Connection": "close", "X-Vita-Npid": self.npid,
                   "X-Vita-Url": "https://unchartedfff.psv.online.scea.com" + path}
        if method == "POST":
            headers["Content-Length"] = str(len(data))
        c.request(method, path, body=data if method == "POST" else None, headers=headers)
        r = c.getresponse()
        out = r.read()
        assert r.getheader("Content-Length") == str(len(out)), "server must send Content-Length"
        c.close()
        return r.status, out.decode("utf-8", "replace")

    def post(self, func, body):
        status, text = self.raw("POST", "/" + func, body)
        assert status == 200, (func, status)
        return check_response(text)


def secret(n):
    return "".join(KEYS_ALPHA[(n * 7 + i * 13) % len(KEYS_ALPHA)] for i in range(16))


def play(port):
    a, b = Console(port, "PlayerA"), Console(port, "PlayerB")

    # Login (MultiplayerPage.OnConnectCompleted -> SessionLogin: body "version=" + PATCHER_VERSION)
    for c in (a, b):
        r = c.post("login", "version=2")
        assert r["action"] == "login"
        res = r["result"]
        assert res["state"] == 0 and res["telemetry"] == 0 and res["motd"] == "" and "motdIndex" in res, res
    print("login ok")

    # Patcher: 404 (the game keeps its built-in uga.json / cards / strings)
    assert a.raw("GET", "/patcher/version.json")[0] == 404

    # A (Matching2 room creator) creates the game: CreateInviteOnServer -> create/<id>
    gid, sA, shared, sB = secret(1), secret(2), secret(3), secret(4)
    r = a.post(f"create/{gid}", f"secret={sA}&shared={shared}&moveTO=93600&inviteTO=604800")
    assert r["action"] == "create" and r["result"]["gameId"] == gid
    assert check_game(r["result"])["state"] != "-1"            # ProcessCreateResponse -> MATCHING_GAME_CREATED
    print("create ok:", r["result"]["state"])

    # B got the invite in a room message; AcceptMatchingGame -> HandleAcceptInviteResponse -> accept/<id>
    pinfo = json.dumps({"avatar": "", "cardback": "cardback_01", "rank": 1, "packs": "uga",
                        "exclude": "", "unlockHex": "fffff0", "collectionHex": "0f0f"}, separators=(",", ":"))
    r = b.post(f"accept/{gid}", f"secret={sB}&shared={shared}&playerInfo={pinfo}")
    res = check_game(r["result"])
    assert r["action"] == "accept" and res["state"] == "1" and res["player"] == 1, res
    seed0 = res["seed"]
    assert seed0 > 0 and res["move"] == 1
    print("accept ok: creator to move, seed", seed0)

    # A gets B's room message -> EVENT_MP_CHECKGAME -> list info=<id>:<secret> -> info/<id>
    r = a.post("list", f"info={gid}:{sA}")
    assert r["action"] == "list" and r["result"] == [{"gameId": gid, "state": "1"}], r
    r = a.post(f"info/{gid}", f"secret={sA}")
    res = check_game(r["result"])
    assert r["action"] not in ("login", "list", "revoke", "create", "accept", "decline", "move", "final")
    assert res["player"] == 0 and res["seed"] == seed0 and json.loads(res["playerInfo"])["cardback"] == "cardback_01"
    print("creator info ok (rival playerInfo delivered)")

    # Moves: UgaBoard.SendMove -> EVENT_MOVE {json, board} -> move/<id> secret&move=escape(json)&board=crc
    moves = [
        (a, sA, 0, {"p": 0, "faction": [3], "resource": [1, 2], "fortune": [{"c": "Drake & Sully", "s": 2}]}),
        (b, sB, 1, {"p": 1, "faction": [], "resource": [5], "fortune": [{"c": "Elena 50%+", "s": 1}]}),
        (a, sA, 0, {"p": 0, "faction": [], "resource": [], "fortune": [{"c": "Chloe", "s": 4}]}),
        (b, sB, 1, {"p": 1, "faction": [7], "resource": [], "fortune": []}),
        (a, sA, 0, {"p": 0, "faction": [], "resource": [9], "fortune": [{"c": "Final blow", "s": 3}]}),
    ]
    seed = seed0
    for i, (me, sec, p, mv) in enumerate(moves):
        rival, rsec = (b, sB) if me is a else (a, sA)
        js = json.dumps(mv, separators=(",", ":"))
        crc = 0x80000000 + i * 12345                       # uint above 2^31: iBoard is uint
        r = me.post(f"move/{gid}", f"secret={sec}&move={as3_escape(js)}&board={crc}")
        res = check_game(r["result"])
        assert r["action"] == "move" and res["state"] == ("2" if p == 0 else "1"), res
        assert res["lastSeed"] == seed and res["seed"] != seed and res["move"] == i + 2
        # The mover may resend after a timeout: must not be rejected or applied twice
        r2 = me.post(f"move/{gid}", f"secret={sec}&move={as3_escape(js)}&board={crc}")
        assert r2["result"]["state"] == res["state"] and r2["result"]["move"] == i + 2
        # Moving out of turn fails (client sets RETRY_MOVE)
        if i == 0:
            bad = me.post(f"move/{gid}", f"secret={sec}&move={as3_escape('{}')}&board=1")
            assert bad["result"]["state"] == "-1", bad
            bad = rival.post(f"move/{gid}", f"secret=WRONGSECRET&move=x&board=1")
            assert bad["result"]["state"] == "-1", bad
        # The rival polls (MultiplayerStatus.CheckGame / HandleCheckGames) and fetches the game
        r = rival.post("list", f"info={gid}:{rsec}")
        assert r["result"] == [{"gameId": gid, "state": res["state"]}]
        r = rival.post(f"info/{gid}", f"secret={rsec}")
        res = check_game(r["result"])
        assert json.loads(res["lastMove"]) == mv, (res["lastMove"], mv)
        assert res["board"] == crc and res["lastSeed"] == seed and res["move"] == i + 2
        assert res["player"] == 1 - p
        seed = res["seed"]
    print(f"{len(moves)} moves relayed (escape/unescape, CRC, seeds, retries) ok")

    # Game over is decided on both consoles; each then clears it (HandleDeleteResponse -> final/<id>)
    r = a.post(f"final/{gid}", f"secret={sA}")
    assert r["action"] == "final" and r["result"] == {"gameId": gid, "state": "20"}
    r = b.post(f"final/{gid}", f"secret={sB}")
    assert r["result"]["state"] == "20"
    r = a.post("list", f"info={gid}:{sA}")
    assert r["result"] == [{"gameId": gid, "state": "30"}]
    print("final ok (game removed after both cleared it)")

    # Second game: B resigns during A's turn -> quit/<id> -> A sees STATE_CANCEL1 ('24')
    gid2, sA2, sh2, sB2 = secret(5), secret(6), secret(7), secret(8)
    a.post(f"create/{gid2}", f"secret={sA2}&shared={sh2}&moveTO=0&inviteTO=604800")
    r = b.post(f"accept/{gid2}", f"secret={sB2}&shared={sh2}&playerInfo={pinfo}")
    assert r["result"]["nextmove"] == 0                    # moveTO 0 = unlimited
    r = b.post(f"quit/{gid2}", f"secret={sB2}")
    assert r["action"] == "quit" and r["result"]["state"] == "24", r
    r = a.post(f"info/{gid2}", f"secret={sA2}")
    assert r["result"]["state"] == "24"
    print("resign ok")

    # Server lost a game: list says MISSING (30) -> ProcessMissing -> RefreshGame re-uploads it
    gid3 = secret(9)
    r = a.post("list", f"info={gid3}:{sA}")
    assert r["result"] == [{"gameId": gid3, "state": "30"}]
    body = (f"player=0&state=2&moveTO=93600&inviteTO=604800&created=1700000000&move=3&seed=777&"
            f"lastMoveTime=1700000100&secret={sA}&shared={sh2}&lastSeed=555&board=4000000000&"
            f"lastMove={as3_escape(json.dumps({'p': 0}))}")
    r = a.post(f"refresh/{gid3}", body)
    res = check_game(r["result"])
    assert r["action"] == "refresh" and res["state"] == "2" and res["seed"] == 777 and res["board"] == 4000000000
    print("refresh ok")

    # Telemetry and unknown functions are accepted
    assert a.post("stats/add", 'name=x&player={"a":1}&cards=[]')["action"] == "telemetry"
    assert a.post("stats/addturn", 'turn={"t":1}')["action"] == "telemetry"
    r = a.post("whatever/abc", "secret=1")
    assert isinstance(r["result"], dict)

    # Size guard: a huge playerInfo is dropped rather than making the client reject the response
    gid4, sh4 = secret(10), secret(11)
    a.post(f"create/{gid4}", f"secret={sA}&shared={sh4}&moveTO=0&inviteTO=0")
    big = json.dumps({"unlockHex": "f" * 1200})
    b.post(f"accept/{gid4}", f"secret={sB}&shared={sh4}&playerInfo={big}")
    r = a.post(f"info/{gid4}", f"secret={sA}")
    assert "playerInfo" not in r["result"]
    print("size guard ok")
    print("UGA SERVER TEST PASSED")


def main():
    if len(sys.argv) > 1:
        play(int(sys.argv[1]))
        return
    httpd, _ = uga_server.make_server("127.0.0.1", 0, log_path=None)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        play(httpd.server_address[1])
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    main()
