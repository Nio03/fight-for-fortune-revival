# What it took: bringing Fight for Fortune online on Vita3K

Sony shut down Uncharted: Fight for Fortune's online services on 2019-09-03. This page lists what
stood between the game and a working online match on Vita3K, what fixed each part, and which of it
applies to other PS Vita games. The details are in [PROTOCOL.md](PROTOCOL.md) (the game server) and
in [vita-np-server](https://github.com/Nio03/vita-np-server) (the room server).

## The game's online, in short

- **Matchmaking** uses NP Matching2 rooms. A console searches for a 2-slot room with the same rank
  attribute, joins it or creates one, and the two members exchange room messages; the creator's
  invite travels that way.
- **Everything else** goes to an HTTP game server (`unchartedfff.psv.online.scea.com`): login, the
  list of games, invites, every move, game over. Matches are asynchronous: each turn is a POST, and
  the rival finds it by polling.
- **No peer-to-peer.** The game imports no signaling functions.

So it needs two servers: a Matching2 room server and its own game server.

## Emulator side (the Vita3K fork)

Each item below is a change in [Nio03/Vita3K](https://github.com/Nio03/Vita3K/tree/online), branch `online`.

### 1. Signed in is not online

Vita3K's "PSN Signed In" reported the state SIGNED_IN. Fight for Fortune's online menus need
**ONLINE** (state 3); in any other state they say "Not signed-in".

**Fix:** with an NP Server set in Settings > Network, the fork reports ONLINE.
**Other games:** yes. Any game that checks for ONLINE before opening its online modes.

### 2. The terms-of-use dialog nobody had named

Before going online, the game opens Sony's NP terms-of-use (EULA) dialog. Its five functions in
SceCommonDialog have no names in any NID database: `0x33626E2C` Init, `0xB7D4C911` GetStatus,
`0xD1858A78` GetResult, `0xBEBAEF25` Term, `0xB55CF0E3` Abort. The game counts the terms as
accepted only when word 2 of GetResult's result (the accepted version) is not 0. Init's parameter
holds the previously accepted version at offset 0x5C.

**Fix:** Vita3K already answered GetStatus with "finished"; the fork implements the other four,
and the terms are accepted at once.
**Other games:** yes. Any game that shows the online terms dialog.

### 3. Matching2 was not implemented

Every Matching2 function in Vita3K was a stub.

**Fix:** the fork implements the room part of Matching2 as a client of vita-np-server over TCP.
Callbacks run from `sceNpCheckCallback`, on the guest thread that calls it, after the call that
started them has returned.

One detail matters for anyone implementing Matching2: the **room event and room message callbacks
take no error code**. The old RPCS3 PSP2 header, the usual reference, has one; read from the game's
code, it is not there.

**Other games:** yes, for games that use rooms and room messages. Games that need lobbies or
signaling (real-time peer-to-peer) need more work.

### 4. Reaching a dead HTTPS server

The game's HTTP goes through Sony's own `libhttp` and `libssl` modules, which Vita3K runs as real
(LLE) code over host sockets. They connect to the real, dead host over real TLS. Vita3K's own (HLE)
HTTP implementation could take over, but its plain-HTTP path is broken on Windows (it uses the C
runtime's `_read`/`_write` on sockets).

**Fix:** the fork's **HTTP Redirect** setting. When set, `libhttp` and `libssl` run HLE, and every
HTTP and HTTPS request of the game is sent as plain HTTP to the configured server with the same
method, path, headers and body. Two headers are added: `X-Vita-Url` (the original URL) and
`X-Vita-Npid` (the user's online ID, which this game never sends itself).
**Other games:** yes. Any game whose online needs its own HTTP(S) server: set the redirect in that
game's custom config and write the server.

## Game side (this repository's server)

### 5. The code that counts is in the patch

The online menus are ActionScript 3 (Scaleform) inside `carddata.bin`. The v1.01 patch replaces
those SWFs with the ones in `carddata.patch.bin`: the unpatched client logs in with `fake=1`, the
patched one with `version=2`. The protocol was read from the patched SWFs with a small AVM2
disassembler.

### 6. The protocol

Every request is a POST to `<base URL><function>[/<gameId>]`. The client builds the bodies by hand
(not URL-encoded), generates game ids and per-player secrets itself, and only accepts responses
that start with `{`, are valid JSON and are at most 1000 characters long. The full protocol, the
game states and the match flow are in [PROTOCOL.md](PROTOCOL.md).

The patcher requests at boot (`/patcher/*.json`, `cards.csv`) can simply fail: the game keeps the
data it shipped with, which is also what keeps both consoles' boards identical.

### 7. An off-by-one that ate the first move

The server's `move` field is the number of the turn to be played next: **1 before any move**, plus
one per move. The board replays the rival's last move only when `move - 1` equals its own turn
counter, which starts at 1. Counting from 0 made the second player silently drop the first move:
the match went on with one card missing on one side. It was found in the first live match and
confirmed in the second.

### 8. Seeds and board checks

Both consoles must build identical boards. The server owns the random seed: on every move it
keeps the previous one as `lastSeed` and makes a new `seed`. The receiving console replays the
rival's move with `lastSeed`, compares its board's CRC32 with the one the mover posted, and plays its
own turn with `seed`. A full 12-move match ran with no discrepancy.

### 9. The trophy is decided on the console

"Kitty Got Wet" (win your first online match) is unlocked by the game itself when it leaves the
board after an online game it **won on the board**. The server never sends a winner. A rival's
resignation does not count. The unlock was confirmed in a real match.

## Testing on one PC

Two portable Vita3K instances, each with its own user name (online ID), savedata and trophies, and
the firmware and game shared read-only: `tools/setup_instances.ps1` builds them. With its log level
set to Trace (0), Vita3K shows the game's own debug output (TTY), which made most of this work visible.

## Not done or not tested yet

- Two PCs over a network (the same TCP and HTTP paths, but not tried yet).
- **Ranked matches.** Both live matches were random (unranked). Ranked matchmaking only pairs players
  of the same rank level, and ranks and leaderboards use NP Score, which the fork does not implement:
  leaderboards are not expected to work.
- Friend invites (by name), and invite and turn timeouts.
- Decoding the room messages that carry the invite (they work; they are logged, not documented).
- A real PS Vita: it would need a plugin that sends Matching2 and the game's HTTPS to these
  servers.
