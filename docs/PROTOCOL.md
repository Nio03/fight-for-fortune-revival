# Uncharted: Fight for Fortune: the HTTP game-server protocol (UgaServerHandler)

This document describes the client side of FfF's asynchronous multiplayer server
(`https://unchartedfff.psv.online.scea.com/`), as read from the game's code and confirmed by live
matches. The replacement server is `server/uga_server.py`, and its test is `server/test_uga_server.py`.
The room side (NP Matching2) is in
[vita-np-server](https://github.com/Nio03/vita-np-server/blob/main/docs/matching2-notes.md).

**Sources.** The game runs Scaleform AS3, and the code that counts is the **v1.01 patch**. Its SWFs are
packed in `ux0/app/PCSA00088/carddata.patch.bin` and supersede the ones in `carddata.bin`:

| SWF | Patched copy | Classes |
|---|---|---|
| Menu | at 0x7bc680 | UgaServerHandler, ServerMgr, MultiplayerPage, CreatePage, UgaGameData, PatcherMgr |
| Board | at 0x3b8180 | UgaBoard, MultiplayerStatus, UgaTrophyMgr |

Both were read with a small AVM2 disassembler. The unpatched SWF in `carddata.bin` logs in with
`fake=1`. The real traffic shows `version=2`, which is what confirms the patched SWF is the one running.

**Confidence labels used below:**
- **[read]**: seen in the disassembly.
- **[traffic]**: seen in traffic captured from the game running in Vita3K.
- **[live]**: confirmed in a full two-console online match (12 moves, played to a win, trophy
  unlocked).
- **[test]**: exercised against the server by the test. That proves the server matches this
  document, not that the game accepts it.
- **[guess]**: inferred, not confirmed.

---

## 1. Transport

- **URL** **[read]**: `m_baseurl + function [+ '/' + gameId]`.
  - `m_baseurl` comes from `uga.json` → `release.serverUrl = "https://unchartedfff.psv.online.scea.com/"`.
  - Every request is a POST with a body, except the patcher's GETs.
- **Native bridge** **[read]**: AS3 does not do HTTP itself.
  - `SendHttpRequest(url, post, id)` dispatches `BridgeEventMgr_http_request {url, post, event: BridgeEventMgr_http_response, id}`.
  - The native side answers with `data.result` set to the response body string.
  - If `result == null` (any transport error, and probably any non-2xx status: **[guess]**), the client
    calls `HttpFailure('onlineHttpError')`.
  - Otherwise it schedules `ParseHttpResponse(m_httpId, result)`.
- **Headers seen** **[traffic]**: `Host: unchartedfff.psv.online.scea.com`, `User-Agent: OneLoopHttp/1.0`,
  `Connection: close`, and `X-Vita-Url: <original URL>`, which the Vita3K fork adds.
  - The client sends **no cookie, no Content-Type, and no NP id**.
  - The fork adds `X-Vita-Npid: <online id>`, and the server keys players on it.
  - The client never uses a session token. Identity inside a game is the per-player **secret** (§4).
- **Body** **[read]**: built by string concatenation, so it is form-like but **not** urlencoded:
  - `move=` is AS3 `escape()`d.
  - `playerInfo=` is raw JSON and can itself contain `&` and `=`.
  - `info=` is `id:secret,id:secret`.
  - The server therefore splits only on an `&` that starts a known key, then applies `unescape()`, which
    decodes `%XX` and `%uXXXX` and leaves `+` as `+`.
- **Response transport**: the server always sends `Content-Length` and `Connection: close`.

## 2. Response envelope **[read]**

`UgaServerHandler.ParseHttpResponse` requires three things. If any fails, it calls
`HttpFailure('onlineHttpErrorJSON')`, which raises `UgaBridgeEvents_move_failed` and an error popup:

- `str.length <= 1000`
- the first character is `{`
- the body JSON-decodes

The server checks the size, and drops `playerInfo` first if a response would exceed it.

```json
{"action": "<name>", "serverTime": <unix seconds>, "result": <object or array>}
```

- **`serverTime`**: Unix time in seconds. `GetServerDate()` is `new Date(m_serverTime * 1000)`, and
  `ProcessListResponse` computes `m_timeDelta = serverTime*1000 - <request time>`. The client uses that
  delta for every countdown.
- **`result.state`**, checked before dispatch when `result` is an object:
  - `"30"` (MISSING) → `ProcessMissing`: the client re-uploads the game with `refresh/`.
  - `"-1"` (FAILURE) → the failure branch of each handler.
- **Dispatch on `action`:**

| action | handler |
|---|---|
| `login` | ProcessLoginResponse → ProcessLoginResult (needs `serverTime`) |
| `list` | ProcessListResponse (`result` is an **array**) |
| `revoke` | state `12`/`11` → RemoveGame |
| `create` | ProcessCreateResponse |
| `accept` | ProcessAcceptResponse |
| `decline` | decline handler (removes the invite) **[handler name not recorded]** |
| `move` | ProcessMoveResponse |
| `refresh` | ProcessUpdateResponse |
| `final` | state `"20"` → RemoveGame |
| `quit` | ProcessUpdateResponse |
| `telemetry` | ignored |
| anything else (the server uses `info`) | ProcessUpdateResponse → FromServer on the game with that `gameId` |

## 3. Requests (all POST) **[read]**

`<id>` is the 16-character game id. **The client generates game ids and secrets**, using the
`UgaGameData.keys` alphabet.

| Path | Body | Sent when | Expected result |
|---|---|---|---|
| `login` | `version=2` **[traffic]** | Online menu connect (SessionLogin) | `{state, telemetry, motd, motdIndex}` §5 |
| `list` | `info=<id>:<secret>[,<id>:<secret>...]` | MP page refresh / CheckGames, all local games | array `[{gameId, state}]` |
| `info/<id>` | `secret=<mine>` | list said a game's state changed (HandleUpdateGame) | game object §4 |
| `create/<id>` | `secret=<creator>&shared=<shared>&moveTO=<iPlayInterval>&inviteTO=<iInviteTimeout>` | creator, CreateInviteOnServer | game object (state `10`) or failure |
| `accept/<id>` | `secret=<new joiner secret>&shared=<shared>&playerInfo=<raw JSON>` | joiner after receiving the invite | game object as player 1 |
| `decline/<id>` | `secret=<…>&shared=<shared>` | joiner declines | game object (state `11`) |
| `revoke/<id>` | `secret=<creator>` | creator cancels an open invite | `{gameId, state:"12"}` |
| `expire/<id>` | `secret=` | invite timed out locally | game object |
| `move/<id>` | `secret=<mine>&move=<escape(JSON)>&board=<uint CRC32>` | after each turn (UgaBoard.SendMove → EVENT_MOVE) | game object, turn passed |
| `quit/<id>` | `secret=` | resign | game object (state `23`/`24`) |
| `discrepancy/<id>`, `syncerror/<id>` | `secret=` | board CRC mismatch / desync | game object (dispute) **[guess on result]** |
| `refresh/<id>` | see below | after a MISSING (`30`) answer | game object |
| `final/<id>` | `secret=` | game over / delete | `{gameId, state:"20"}` → RemoveGame |
| `stats/add` | `name=…&player=<JSON>&cards=<JSON>` | telemetry (only if login `telemetry` ≠ 0) | ignored |
| `stats/addturn` | `turn=<JSON>` | telemetry | ignored |

**`refresh/<id>` body:**

```
player=<0|1>&state=<sState>&moveTO=&inviteTO=&created=&move=<iMoveCount>&seed=&lastMoveTime=&secret=&shared=
```

It adds `playerInfo=` (joiner while `move < 4`) and `lastSeed=&board=&lastMove=` once moves exist. The
client re-creates the server's copy of the game from its own.

**Units.** `moveTO` is `iPlayInterval` in **seconds** **[read]**: the timers compute
`lastMove + iPlayInterval*1000` in ms, and `UNLIMITED` is a special value.
- uga.json `mpTurnDuration` is **1560** in the patch and was 4320 in the original. The
  `quickfightDuration` list (`15,60,360,1440,4320,10080`) shows these are minutes, so 1560 min = 26 h =
  93 600 s **[guess on the min→s conversion]**.
- `mpInviteDuration` is 0.

## 4. Game object (what `UgaGameData.FromServer` reads) **[read]**

FromServer loops over the result's keys. Unknown keys are ignored, and a missing key leaves the local
value unchanged.

| key | type | client effect |
|---|---|---|
| `gameId` | string | must equal `sGameId`, otherwise the object is skipped |
| `state` | **string** | `sState = UpdateState(state)` (`sState` is a String) |
| `seed` | uint | `iSeed`; also sets `iFirstSeed` the first time (when it is 0) |
| `lastSeed` | uint | `iLastSeed` |
| `inviteTO` | unix **seconds**, absolute | `inviteExpiration = inviteTO*1000` |
| `nextmove` | unix **seconds**, absolute | `moveExpiration = nextmove*1000` (0 → timers use `lastMove + iPlayInterval*1000`) |
| `lastMove` | string (move JSON) | `sMove`; the board JSON-decodes and replays it |
| `move` | int | `iMoveCount`. **Number of the turn to be played next: 1 before any move, +1 per move** **[read + live]**. The board replays the rival's `lastMove` only when `move - 1 == turn` (its own turn counter, which starts at 1; UgaBoard.SetLastMove, also LoadGame_2 / ShowNextPlayerWork). Starting at 0 made the joiner drop the creator's first move in the first live match. |
| `board` | **uint** CRC32 | `iBoard`; the board compares it to its own CRC before playing the rival's move |
| `player` | int | `iPlayerNum` if ≥ 0 (requester's player number) |
| `playerInfo` | string (JSON) | only when `iPlayerNum == 0`: `UpdatePlayerInfo(1, …)` = the rival's avatar, card back, rank, packs, unlock/collection hex, excluded cards |

`iBoard`, `iSeed`, `iLastSeed` and `iFirstSeed` are declared `uint`, and `iMoveCount` and `iPlayerNum` are
`int`. The server sends plain JSON numbers.

**Player numbers.** The creator is player 0 and the joiner is player 1. The online game definition has
`firstPlayer: 1`, which means the creator moves first **[read in uga.json; live]**.

**Seeds and board consistency.** Both consoles must build identical boards: the same draws and the same
RNG.
- The server owns `seed`. The board CRC check (ShowNextPlayerWork) is still present in the patched board.
- Server behaviour **[live: a 12-move match with no discrepancy or syncerror]**:
  - At accept, generate a random `seed`.
  - On each move: `lastSeed = seed`, `seed = new random`, `move += 1`, `board = posted CRC`,
    `lastMove = posted move JSON`, the state flips to the other player, and `nextmove = now + moveTO`.
  - The client replays the rival's move with `lastSeed`, checks `board`, and then plays its own turn with
    `seed`.

## 4b. States (`UgaGameData` constants; always sent as strings)

| value | meaning | value | meaning |
|---|---|---|---|
| `1` / `2` | MOVE0 / MOVE1: player 0 / 1 to move | `20` | FINAL (deleted) |
| `10` | INVITE (created, not yet accepted) | `21` / `22` | END |
| `11` | DECLINED | `23` / `24` | CANCEL: player 0 / 1 resigned |
| `12` | REVOKE | `25` / `26` | TIMEOUT |
| `13` / `14` | invite expired | `27` / `28` | DISPUTE |
| `30` | MISSING (client re-uploads with `refresh/`) | `31` / `32` | REFRESH |
| `-1` | FAILURE | | |

The client also has local-only states, such as MATCHING and RETRY_INVITE / RETRY_MOVE, which the server
never sends.

## 5. Login, MOTD and maintenance **[read]**

`ProcessLoginResult(result)`:

- **`state`** is the server status: `0` ON, `1` PATCHREQUIRED (new in the patch), `2` MAINTENANCE,
  `98` RETIRING_SOON, `99` OFF. Any value other than 0 shows the matching popup and blocks or limits
  online play.
- **`telemetry`**: `0` turns off `stats/*` uploads.
- **`motd`** and **`motdIndex`**: the message of the day is shown when `motdIndex` differs from the last
  one seen. Send `motd: ""` and `motdIndex: 0` to show nothing.

The server answers `{"state":0,"telemetry":0,"motd":"","motdIndex":0}`.

## 6. Patcher **[traffic + read]**

At boot the native PatchMgr GETs the following, and only then does the client POST `login`:

- `/patcher/version.json`
- `/patcher/strings_en.json` (twice)
- `/patcher/uga.json`
- `/patcher/cards.csv` (twice)

- The patcher's savedata cache files on the user's install are zero-filled.
- AS3 `PatcherMgr` defaults to *ready* and raises `EVENT_READY` either way. The real run reached `login`
  after these GETs, so failing them is not fatal.

The server **returns 404** for `/patcher/*`, so the game keeps its built-in v1.01 uga.json, cards
and strings. That is the content the game shipped with, and both consoles use the same data, which board
consistency requires.

`--patcher-dir DIR` serves files from DIR if that is ever needed. Only use it with real server files: a
wrong `uga.json` or `cards.csv` would change rules or cards.

## 7. Match flow, end to end

The room side (NP Matching2 rooms and room messages) goes through vita-np-server. The HTTP side:

1. **Login.** Both consoles POST `login` → state 0.
2. **Matchmaking (CreatePage)** **[read; live for random matches]**.
   - Random and ranked play search for or create a Matching2 room whose attribute `0x4C` is the
     `roomrank`: **0 for random** (`OnCreateRandom`) and **the player's rank level for ranked**
     (`OnCreateRanked` → `GetRankLevel`), so ranked players only meet players of the same level.
     Both live matches were random (`bRanked: false`); **ranked is untested**.
   - In the patch, CreatePage re-joins if the room is destroyed (`OnMatchingRoomDestroyed`) and has a
     timeout (`GetCreatePageTimeout`).
   - The console that created the room acts as **creator** **[live]**: it generates `gameId`, its
     `secret` and the `shared` secret, and POSTs `create/<id>`.
   - For a game in state MATCHING, `ProcessCreateResponse` does **not** apply FromServer. It only
     dispatches `EVENT_MATCHING_GAME_CREATED(sGameId)` when `result.state != "-1"` (null on failure).
   - The creator then sends the invite to the other room member as a room message: `SerializeInvite`.
     - It carries `sGameId`, `sCreator`, `sGameSharedSecret`, player 0's avatar, card back, rank, packs,
       unlock/collection hex and excluded cards, plus `iInviteTimeout`, `iPlayInterval`, `iPlayTimeout`,
       `bRanked`, `iStartingCoins`, `iStartingHealth` and `iStartingFaction`.
3. **Accept.**
   - The joiner builds its game with `CreateOnlineFromInvite`, generates its own secret, and POSTs
     `accept/<id>` with `shared` and its `playerInfo`.
   - The server stores player 1, sets state `1` (creator to move), creates `seed`, and answers with the
     game as player 1.
   - The joiner tells the creator through a room message, which triggers `EVENT_MP_CHECKGAME` on the
     creator **[guess on the exact message]**.
   - The creator then does `list` → state changed → `info/<id>`, and receives the seed and the joiner's
     `playerInfo`.
4. **Turns.**
   - The player to move plays a turn on the board. `UgaBoard.SendMove` builds
     `EVENT_MOVE {gameId, json, board}`.
     - The patched board returns early, sending nothing, when `m_turnInfo.fortune.length == 0`.
     - The menu side POSTs `move/<id>`.
   - The response flips the state to the rival (`ProcessMoveResponse` → FromServer).
   - **Fetching** is polling, because nothing is pushed over HTTP:
     - In-game, `MultiplayerStatus` checks every 120 s or when the refresh icon is clicked.
     - The MP menu page `OnTimer` runs `CheckGames` every `REFRESH_TICKS = 300` timer ticks, with
       `REFRESH_MINIMUM = 10` between manual refreshes.
   - Each check is `list` (`info=id:secret`). Only games whose state differs from the local `sState` get
     `info/<id>`. A wrong secret or FAILURE in the list is ignored, and MISSING triggers `refresh/`.
   - `TellRival` also sends a native in-game message so the rival refreshes sooner **[read; may not work
     on Vita3K]**.
   - On `info`, the board replays `lastMove`, checks `board` against its own CRC, and then it is the
     local player's turn.
5. **Game over.**
   - Both consoles decide the game locally after replaying the final move. No "winner" is ever sent to
     the server.
   - The finishing player's last `move/` is fetched by the loser like any other move.
   - Each side then clears the game with `final/<id>` → `{state:"20"}` → RemoveGame.
   - The server deletes the game once both sides have sent `final`. If the rival never joined, the
     first `final` deletes it.
   - Resign is `quit/<id>` → `23`/`24`. Invite cancel is `revoke/`. Desync is `discrepancy/` or
     `syncerror/`.

## 8. "Kitty Got Wet" (TROPHY_MULTIPLAYER, index 10) **[read]**

- `UgaMenu.OnGameDeinit` unlocks trophy 10 when the game type is `TYPE_ONLINE`, the local player
  **won**, and the build is not the demo. The unlock is purely client-side; the server only has to carry
  a valid game to the end.
- `won` is set in the board's game-over animation (GameOverAnimation_2) for the local human's `iPlayer`.
  Win by actually reducing the rival's health on the board.
- **[live]** Confirmed: the winner of a full match through these servers got "Kitty Got Wet" when
  leaving the board (rival health 25 → -13, `sReason: winKill`).
- **[read]** A rival's resignation (`quit/` → state 23/24) does not go through the board's game over,
  so it does not unlock the trophy.

## 9. Open questions and guesses

1. **The exact room-message types** that carry the invite and the accepted notice. The flow works
   live; the messages are logged by vita-np-server but not decoded here.
2. **Seed lifecycle**: rotating the seed on every move worked in a full live match. If boards ever
   disagree, look at the CRC check (ShowNextPlayerWork) and the discrepancy/syncerror requests first.
3. **`create` response for a non-matching (friend) invite**: FromServer is applied, so the server sends
   the full game with state `10`.
4. **Responses to `discrepancy`, `syncerror` and `expire`** are not handled specially (default →
   ProcessUpdateResponse), so the server returns the game with the new state. The exact codes the real
   server used are unknown.
5. **The min→s conversion for `moveTO`** (93 600 s is assumed for 1560 min). The server just stores
   whatever the client sends.
6. **The `list` answer for a wrong secret**: `-1` is ignored by the client, so it is harmless.
7. **Telemetry**: the server answers `telemetry: 0`. If the client still posts `stats/*`, the server
   answers `action: "telemetry"`, which is ignored.
8. **Ranked play and leaderboards**: ranked matchmaking only differs in the room attribute (§7), but
   ranks and leaderboards go through NP Score (`sceNpScoreRecordScore`, `GetRankingByRange`,
   `GetRankingByNpId`, the menu's `EVENT_RANK_*` and `EVENT_LEADERBOARD_*`), which the Vita3K fork
   does not implement. Untested; leaderboards are not expected to work.

## 10. The server

```
python server/uga_server.py [--host 127.0.0.1] [--port 31380] [--log uga_traffic.jsonl] [--state FILE] [--patcher-dir DIR] [-v]
```

- **Stack**: stdlib ThreadingHTTPServer, GET and POST, always `Content-Length` and `Connection: close`.
- **Traffic log**: one jsonl record per request: `t`, `npid`, `method`, `path`, `orig_url`, `body`,
  `status`, `response`.
- **Identity**:
  - Inside a game, the poster's `secret` decides who it is. A wrong secret gets FAILURE (`-1`).
  - The shared secret identifies player 1 before accept.
  - `X-Vita-Npid` is used only when no secret is sent, and is recorded per player. Players default to
    `anon`.
- **State**: in memory by default. `--state` persists games across restarts.
- **Unknown paths** are logged and answered `{"action":"<path head>","serverTime":…,"result":{}}`, which
  falls to ProcessUpdateResponse and does nothing.
- **Robustness**:
  - Responses are capped at 1000 characters by dropping `playerInfo`.
  - A re-sent identical move is answered idempotently.
  - A move out of turn gets `-1`, so the client retries.

The test (`python server/test_uga_server.py`, or `… <port>` against a running server) has two consoles
(`PlayerA`, `PlayerB`) play:

1. login, then patcher 404
2. create → accept → the creator's list/info (the rival's playerInfo)
3. 5 moves: escaped JSON, uint CRC, seed rotation, resend, out-of-turn and wrong-secret rejection, and the
   rival's list/info replay
4. final by both
5. a second game resigned
6. a MISSING → refresh re-upload
7. telemetry, an unknown path, and the size guard

Each response is checked against the rules in §2/§4. It passes both in-process and against the CLI
server.
