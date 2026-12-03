#!/usr/bin/env python3
"""Game server for Uncharted: Fight for Fortune's online (asynchronous) multiplayer.

The game's menu SWF (UgaServerHandler, from carddata.patch.bin) talks to
https://unchartedfff.psv.online.scea.com/<function>[/<gameId>] with form-encoded POST bodies and
expects a JSON object back: {"action": ..., "serverTime": <unix s>, "result": ...}. The Vita3K fork
sends those requests to this server over plain HTTP (Settings > Network > HTTP Redirect). The
protocol is documented in ../docs/PROTOCOL.md; everything the client parses is answered here in
that exact shape.

Players are identified per game by the secret each client generates (game id and secrets are made
by the client), and per console by the X-Vita-Npid header that the Vita3K fork adds.

Usage: python uga_server.py [--host 127.0.0.1] [--port 31380] [--log uga_traffic.jsonl]
                            [--state uga_state.json] [--patcher-dir DIR] [-v]
"""

import argparse
import json
import os
import random
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

# Game states (UgaGameData constants; the server always sends them as strings)
S_MOVE = ("1", "2")             # STATE_MOVE0/1: player 0/1 is to move
S_INVITE = "10"
S_DECLINED = "11"
S_REVOKE = "12"
S_EXPIRED = ("13", "14")        # STATE_EXPIRED_INVITE0/1
S_FINAL = "20"
S_CANCEL = ("23", "24")         # STATE_CANCEL0/1: player 0/1 resigned
S_DISPUTE = ("27", "28")        # STATE_DISPUTE0/1
S_MISSING = "30"
S_FAILURE = "-1"

# UgaServerHandler.ParseHttpResponse rejects any response longer than this many characters
MAX_RESPONSE = 1000

# Form keys the client sends. Values are not percent-encoded consistently (playerInfo is raw JSON,
# move is AS3 escape()d), so the body is split only on '&' that starts one of these keys.
FORM_KEYS = ("secret", "shared", "playerInfo", "moveTO", "inviteTO", "move", "board", "player", "state",
             "created", "seed", "lastMoveTime", "lastSeed", "lastMove", "info", "version", "fake", "name",
             "cards", "turn")
_SPLIT = re.compile(r"&(?=(?:%s)=)" % "|".join(FORM_KEYS))


def as3_unescape(s):
    """Inverse of AS3 escape(): %XX and %uXXXX; '+' stays '+' (escape() never encodes spaces as '+')."""
    def rep(m):
        g = m.group(0)
        return chr(int(g[2:], 16)) if g[1] in "uU" else chr(int(g[1:], 16))
    return re.sub(r"%[uU][0-9A-Fa-f]{4}|%[0-9A-Fa-f]{2}", rep, s)


def parse_form(body):
    out = {}
    if not body:
        return out
    for part in _SPLIT.split(body):
        k, _, v = part.partition("=")
        out[k] = as3_unescape(v)
    return out


def to_int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


class Game:
    FIELDS = ("id", "state", "secrets", "shared", "npids", "move_to", "invite_to", "created", "invite_expires",
              "next_move", "seed", "last_seed", "move_count", "board", "last_move", "last_mover", "player_info",
              "final", "updated", "history")

    def __init__(self, gid):
        self.id = gid
        self.state = S_INVITE
        self.secrets = ["", ""]      # per-player secret (player 0 = creator, player 1 = joiner)
        self.shared = ""             # shared secret, known to both from the invite / room message
        self.npids = ["", ""]
        self.move_to = 0             # seconds per move (client's iPlayInterval; 0 = unlimited)
        self.invite_to = 0           # seconds an invite stays open (client's iInviteTimeout)
        self.created = int(time.time())
        self.invite_expires = 0
        self.next_move = 0
        self.seed = random.randint(1, 0x7FFFFFFF)
        self.last_seed = 0
        # `move` is the number of the turn to be played next: 1 before any move, +1 per move. The board
        # replays the rival's lastMove only when move - 1 == its own turn (UgaBoard.SetLastMove; also
        # LoadGame_2, ShowNextPlayerWork), and its turn starts at 1. Starting at 0 made the second player
        # drop the first move (seen live 2026-12-03: B stayed on turn 1 with A's card missing).
        self.move_count = 1
        self.board = 0               # board CRC32 sent with the last move (uint)
        self.last_move = ""          # last move's JSON, decoded (client JSON-decodes it as sMove)
        self.last_mover = -1
        self.player_info = ""        # player 1's info JSON (avatar, cardback, rank, packs, ...)
        self.final = [False, False]
        self.updated = time.time()
        self.history = []            # every move: {p, move, board, seed}

    def to_dict(self):
        return {f: getattr(self, f) for f in self.FIELDS}

    @classmethod
    def from_dict(cls, d):
        g = cls(d["id"])
        for f in cls.FIELDS:
            if f in d:
                setattr(g, f, d[f])
        return g

    def who(self, secret, npid):
        """Player number (0/1) for a request on this game, or None."""
        if secret:
            for p in (0, 1):
                if self.secrets[p] and secret == self.secrets[p]:
                    return p
            if secret == self.shared and not self.secrets[1]:
                return 1             # the invited player before accepting uses the shared secret
            return None              # a wrong secret is never rescued by the npid
        if npid and npid != "anon":  # no secret at all: fall back to the console's NP id
            for p in (0, 1):
                if self.npids[p] == npid:
                    return p
        return None

    def view(self, p):
        """The game as the client's UgaGameData.FromServer reads it, for player p."""
        r = {
            "gameId": self.id,
            "state": self.state,
            "player": p if p is not None else -1,
            "seed": self.seed,
            "lastSeed": self.last_seed,
            "move": self.move_count,
            "board": self.board,
            "nextmove": self.next_move,
            "inviteTO": self.invite_expires,
            "lastMove": self.last_move,
        }
        # FromServer applies playerInfo to the rival slot only for player 0; the joiner re-sends it
        # while move < 4 (RefreshGame), so the creator needs it early in the game.
        if p == 0 and self.player_info and self.move_count <= 4:
            r["playerInfo"] = self.player_info
        return r


class Store:
    def __init__(self, path=None):
        self.lock = threading.RLock()
        self.games = {}
        self.players = {}
        self.path = path
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            self.games = {k: Game.from_dict(v) for k, v in d.get("games", {}).items()}
            self.players = d.get("players", {})

    def save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"games": {k: g.to_dict() for k, g in self.games.items()}, "players": self.players}, f)
        os.replace(tmp, self.path)


class Server:
    def __init__(self, state_path=None, patcher_dir=None, verbose=False, log_path=None):
        self.store = Store(state_path)
        self.patcher_dir = patcher_dir
        self.verbose = verbose
        self.log_path = log_path
        self.log_lock = threading.Lock()

    # ---- helpers ----
    def envelope(self, action, result):
        return {"action": action, "serverTime": int(time.time()), "result": result}

    def encode(self, resp, gid=None):
        body = json.dumps(resp, separators=(",", ":"))
        if len(body) > MAX_RESPONSE and isinstance(resp.get("result"), dict):
            res = dict(resp["result"])
            for drop in ("playerInfo",):
                if drop in res:
                    res.pop(drop)
                    body = json.dumps(dict(resp, result=res), separators=(",", ":"))
                    if len(body) <= MAX_RESPONSE:
                        break
        if len(body) > MAX_RESPONSE:
            print(f"[uga] WARNING: response for {gid} is {len(body)} chars (> {MAX_RESPONSE}); the client will "
                  f"reject it", file=sys.stderr)
        return body

    def failure(self, action, gid):
        return self.envelope(action, {"gameId": gid, "state": S_FAILURE})

    def touch_player(self, npid):
        p = self.store.players.setdefault(npid, {"first": int(time.time()), "logins": 0})
        p["last"] = int(time.time())
        return p

    # ---- dispatch ----
    def handle(self, method, path, body, npid):
        """Returns (status, content_type, body_bytes)."""
        parts = [p for p in urlsplit(path).path.split("/") if p]
        if parts and parts[0] == "patcher":
            return self.patcher(parts[1:])
        form = parse_form(body)
        func = parts[0] if parts else ""
        gid = parts[1] if len(parts) > 1 else ""
        with self.store.lock:
            self.touch_player(npid)
            h = getattr(self, "h_" + func, None)
            if func == "stats":
                resp = self.envelope("telemetry", {})
            elif h:
                resp = h(gid, form, npid)
            else:
                # Unknown: any action that is not a known one goes to ProcessUpdateResponse, which does
                # nothing for an empty result.
                resp = self.envelope(func or "unknown", {})
            self.store.save()
        return 200, "application/json", self.encode(resp, gid).encode("utf-8")

    def patcher(self, rest):
        name = "/".join(rest)
        if self.patcher_dir and name and ".." not in name:
            fn = os.path.join(self.patcher_dir, name)
            if os.path.isfile(fn):
                with open(fn, "rb") as f:
                    return 200, "application/octet-stream", f.read()
        return 404, "text/plain", b"not found"

    # ---- endpoints (function name = first path segment) ----
    def h_login(self, gid, form, npid):
        self.store.players[npid]["logins"] += 1
        self.store.players[npid]["version"] = form.get("version", form.get("fake", ""))
        # MultiplayerPage.ProcessLoginResult: state = server status (0 ON, 1 patch required,
        # 2 maintenance, 98 retiring, 99 off); telemetry 0 = off; motd shown when motdIndex changes.
        return self.envelope("login", {"state": 0, "telemetry": 0, "motd": "", "motdIndex": 0})

    def h_list(self, gid, form, npid):
        out = []
        for item in filter(None, form.get("info", "").split(",")):
            g_id, _, secret = item.partition(":")
            g = self.store.games.get(g_id)
            if not g:
                out.append({"gameId": g_id, "state": S_MISSING})
                continue
            p = g.who(secret, npid)
            out.append({"gameId": g_id, "state": g.state if p is not None else S_FAILURE})
        return self.envelope("list", out)

    def h_info(self, gid, form, npid):
        g = self.store.games.get(gid)
        if not g:
            return self.envelope("info", {"gameId": gid, "state": S_MISSING})
        p = g.who(form.get("secret", ""), npid)
        if p is None:
            return self.failure("info", gid)
        return self.envelope("info", g.view(p))

    def h_create(self, gid, form, npid):
        secret, shared = form.get("secret", ""), form.get("shared", "")
        g = self.store.games.get(gid)
        if g:
            if g.secrets[0] == secret:
                return self.envelope("create", g.view(0))          # retry of the same create
            return self.failure("create", gid)
        if not gid or not secret:
            return self.failure("create", gid)
        g = Game(gid)
        g.secrets[0], g.shared, g.npids[0] = secret, shared, npid
        g.move_to = to_int(form.get("moveTO"))
        g.invite_to = to_int(form.get("inviteTO"))
        g.invite_expires = g.created + g.invite_to if g.invite_to > 0 else 0
        self.store.games[gid] = g
        self.log_event(f"create {gid} by {npid}")
        return self.envelope("create", g.view(0))

    def h_accept(self, gid, form, npid):
        g = self.store.games.get(gid)
        secret, shared = form.get("secret", ""), form.get("shared", "")
        if not g or shared != g.shared:
            return self.failure("accept", gid)
        if g.secrets[1]:
            if g.secrets[1] == secret:
                return self.envelope("accept", g.view(1))          # RetryAccept
            return self.failure("accept", gid)
        if g.state != S_INVITE:
            return self.failure("accept", gid)
        g.secrets[1], g.npids[1] = secret, npid
        g.player_info = form.get("playerInfo", "")
        g.state = S_MOVE[0]                                       # "online" game: firstPlayer 1 = creator
        g.next_move = int(time.time()) + g.move_to if g.move_to > 0 else 0
        g.updated = time.time()
        self.log_event(f"accept {gid} by {npid}: {g.npids[0]} vs {g.npids[1]}")
        return self.envelope("accept", g.view(1))

    def _set_state(self, action, gid, form, npid, new_state, allowed=None):
        g = self.store.games.get(gid)
        if not g:
            return self.envelope(action, {"gameId": gid, "state": S_MISSING})
        p = g.who(form.get("secret", ""), npid)
        if p is None:
            return self.failure(action, gid)
        if allowed is None or g.state in allowed:
            g.state = new_state(p) if callable(new_state) else new_state
            g.updated = time.time()
            self.log_event(f"{action} {gid} by p{p}: state {g.state}")
        return self.envelope(action, g.view(p))

    def h_decline(self, gid, form, npid):
        return self._set_state("decline", gid, form, npid, S_DECLINED, (S_INVITE,))

    def h_revoke(self, gid, form, npid):
        return self._set_state("revoke", gid, form, npid, S_REVOKE, (S_INVITE,))

    def h_expire(self, gid, form, npid):
        return self._set_state("expire", gid, form, npid, lambda p: S_EXPIRED[p], (S_INVITE,))

    def h_quit(self, gid, form, npid):
        return self._set_state("quit", gid, form, npid, lambda p: S_CANCEL[p], S_MOVE)

    def h_discrepancy(self, gid, form, npid):
        return self._set_state("discrepancy", gid, form, npid, lambda p: S_DISPUTE[p], S_MOVE)

    def h_syncerror(self, gid, form, npid):
        return self._set_state("syncerror", gid, form, npid, lambda p: S_DISPUTE[p], S_MOVE)

    def h_move(self, gid, form, npid):
        g = self.store.games.get(gid)
        if not g:
            return self.envelope("move", {"gameId": gid, "state": S_MISSING})
        p = g.who(form.get("secret", ""), npid)
        if p is None:
            return self.failure("move", gid)
        move, board = form.get("move", ""), to_int(form.get("board"))
        if g.state == S_MOVE[1 - p] and g.last_mover == p and g.last_move == move and g.board == board:
            return self.envelope("move", g.view(p))              # resend of a move already applied
        if g.state != S_MOVE[p]:
            return self.failure("move", gid)
        g.history.append({"p": p, "move": move, "board": board, "seed": g.seed, "t": int(time.time())})
        g.last_move, g.board, g.last_mover = move, board, p
        g.last_seed, g.seed = g.seed, random.randint(1, 0x7FFFFFFF)
        g.move_count += 1
        g.state = S_MOVE[1 - p]
        g.next_move = int(time.time()) + g.move_to if g.move_to > 0 else 0
        g.updated = time.time()
        self.log_event(f"move {gid} #{g.move_count} by p{p} ({npid}), board {board}, {len(move)} chars")
        return self.envelope("move", g.view(p))

    def h_refresh(self, gid, form, npid):
        """The client re-uploads a game the server reported missing (state 30)."""
        g = self.store.games.get(gid)
        p = to_int(form.get("player"), -1)
        if p not in (0, 1):
            return self.failure("refresh", gid)
        if not g:
            g = Game(gid)
            g.shared = form.get("shared", "")
            g.state = form.get("state", S_INVITE) or S_INVITE
            g.move_to = to_int(form.get("moveTO"))
            g.invite_to = to_int(form.get("inviteTO"))
            g.created = to_int(form.get("created"), int(time.time()))
            g.move_count = to_int(form.get("move"))
            g.seed = to_int(form.get("seed"), g.seed)
            g.last_seed = to_int(form.get("lastSeed"))
            g.board = to_int(form.get("board"))
            g.last_move = form.get("lastMove", "")
            self.store.games[gid] = g
            self.log_event(f"refresh {gid}: recreated from p{p}")
        elif g.shared and form.get("shared") and form.get("shared") != g.shared:
            return self.failure("refresh", gid)
        g.secrets[p] = form.get("secret", g.secrets[p])
        g.npids[p] = npid
        if p == 1 and form.get("playerInfo"):
            g.player_info = form["playerInfo"]
        g.updated = time.time()
        return self.envelope("refresh", g.view(p))

    def h_final(self, gid, form, npid):
        g = self.store.games.get(gid)
        if not g:
            return self.envelope("final", {"gameId": gid, "state": S_MISSING})
        p = g.who(form.get("secret", ""), npid)
        if p is None:
            return self.failure("final", gid)
        g.final[p] = True
        if all(g.final) or not g.secrets[1 - p]:
            del self.store.games[gid]
            self.log_event(f"final {gid}: removed")
        return self.envelope("final", {"gameId": gid, "state": S_FINAL})

    def log_event(self, msg):
        if self.verbose:
            print(f"[uga] {time.strftime('%H:%M:%S')} {msg}", flush=True)

    def log_traffic(self, rec):
        if not self.log_path:
            return
        with self.log_lock, open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "UgaPseudo/1.0"
    srv = None  # Server

    def log_message(self, fmt, *args):
        pass

    def _serve(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n > 0 else b""
        body = raw.decode("utf-8", "replace")
        npid = self.headers.get("X-Vita-Npid") or "anon"
        status, ctype, out = self.srv.handle(self.command, self.path, body, npid)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(out)
        self.close_connection = True
        rec = {"t": round(time.time(), 3), "npid": npid, "method": self.command, "path": self.path,
               "orig_url": self.headers.get("X-Vita-Url", ""), "body": body, "status": status,
               "response": out.decode("utf-8", "replace") if ctype == "application/json" else f"<{len(out)} bytes>"}
        self.srv.log_traffic(rec)
        if self.srv.verbose:
            print(f"[http] {npid} {self.command} {self.path} {body[:160]!r} -> {status} "
                  f"{rec['response'][:200]}", flush=True)

    do_GET = _serve
    do_POST = _serve


def make_server(host="127.0.0.1", port=31380, **kw):
    srv = Server(**kw)
    handler = type("BoundHandler", (Handler,), {"srv": srv})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    return httpd, srv


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=31380)
    ap.add_argument("--log", default="uga_traffic.jsonl", help="jsonl of every request/response ('' = off)")
    ap.add_argument("--state", default="", help="JSON file to keep games across restarts ('' = memory only)")
    ap.add_argument("--patcher-dir", default="", help="serve /patcher/<file> from here (default: 404)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    httpd, _ = make_server(a.host, a.port, state_path=a.state or None, patcher_dir=a.patcher_dir or None,
                           verbose=a.verbose, log_path=a.log or None)
    print(f"uga pseudo server on http://{a.host}:{a.port}/ (log {a.log or 'off'}, state {a.state or 'memory'})",
          flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
