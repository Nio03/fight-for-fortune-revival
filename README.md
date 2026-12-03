# Fight for Fortune Revival

[![License: GPL-2.0](https://img.shields.io/badge/license-GPL--2.0-blue)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/)

Online multiplayer for **Uncharted: Fight for Fortune** (PS Vita) on the Vita3K emulator, seven
years after Sony shut its servers down.

![The "Kitty Got Wet" trophy, earned in an online match through these servers](docs/media/kitty-got-wet.png)

**Video and discussion:** [the r/vita3k post](https://www.reddit.com/r/vita3k/comments/1yc0txk/uncharted_fight_for_fortunes_online_multiplayer/)

## Status

Working, tested with two Vita3K instances on one Windows PC:

- the online menus, the terms of use and the login
- random (unranked) matchmaking through Matching2 rooms
- a full online match: 12 moves, played to a win
- the online trophy, "Kitty Got Wet"

Not tested yet: **ranked matches** (leaderboards use NP Score, which is not implemented, so they are
not expected to work), two PCs over a network, friend invites, and invite and turn timeouts. See
[docs/DISCOVERIES.md](docs/DISCOVERIES.md#not-done-or-not-tested-yet).

## What you need

- **Your own copy of the game** (PCSA00088) with update 1.01, installed in Vita3K. Nothing from the
  game is included here.
- **The Vita3K fork** with online support: [Nio03/Vita3K](https://github.com/Nio03/Vita3K/tree/online), branch
  `online`. Upstream Vita3K does not have it yet, and there is no prebuilt download yet: build the
  `online` branch with Vita3K's [building guide](https://github.com/Nio03/Vita3K/blob/online/building.md).
- **Python 3.8 or newer**, for the two servers.
- **[vita-np-server](https://github.com/Nio03/vita-np-server)**, the room server that pairs the
  players.

## Play

1. Start both servers:

   ```
   python np_server.py              # in vita-np-server, port 31313
   python server/uga_server.py      # in this repository, port 31380
   ```

2. In the fork, open **Settings > Network**:
   - check **PSN Signed In**;
   - set **NP Server** to `127.0.0.1:31313`.
3. Right-click the game > **Custom Config > Create** > **Network**, and set **HTTP Redirect** to
   `127.0.0.1:31380`. Save. Setting it for this game only keeps other games on their own servers.
4. Each player needs a **different Vita3K user name**: it is your online ID.
5. Start the game, choose **Online Multiplayer** and start a random (unranked) game.

### Two consoles on one PC

`tools/setup_instances.ps1` builds two separate Vita3K instances from your install (with the game
installed and a user created), each with its own user, savedata and trophies, and with both servers
already set. Both start from a copy of your savedata for this game.

```
powershell -ExecutionPolicy Bypass -File .\tools\setup_instances.ps1 -Source <your Vita3K folder> -Build <folder with the fork's Vita3K.exe>
```

Then start `instances\A\run.bat` and `instances\B\run.bat`. Instance A uses your user name and
instance B `FffRival` (`-NameA`, `-NameB` change them). Your install is only read, never changed.

Trophies earned in an instance stay in it. To keep one, back up your install's
`ux0\user\00\trophy\data\NPWR03973_00\TROPUSR.DAT`, then copy the instance's file of the same path
(under `instances\A\bin\portable\fs\`) over it.

### With friends on other PCs

One person runs both servers with `--host 0.0.0.0`. The others reach that computer through a
virtual LAN (Tailscale, ZeroTier) or forwarded TCP ports 31313 and 31380, and use its address in
**NP Server** and **HTTP Redirect**.

There is **no authentication**: anyone who can reach the servers can use any name. Run them for
friends, not on the open internet.

## The game server

```
python server/uga_server.py [--host 127.0.0.1] [--port 31380] [--log uga_traffic.jsonl]
                            [--state games.json] [--patcher-dir DIR] [-v]
```

- `--state` keeps games across restarts. Matches are asynchronous and can last days.
- `--log` writes every request and response to a JSONL file (`''` turns it off).
- `python server/test_uga_server.py` plays two fake consoles through a whole match against it.

## How it works

- [docs/DISCOVERIES.md](docs/DISCOVERIES.md): what stood in the way and what fixed it, and which
  parts apply to other PS Vita games.
- [docs/PROTOCOL.md](docs/PROTOCOL.md): the game server protocol, read from the game's code and
  confirmed in live matches.

## Credits

Reverse engineering, emulator changes and servers by Nio03, with Claude (Anthropic) as a coding
assistant. Built on [Vita3K](https://github.com/Vita3K/Vita3K).

## License

[GPL-2.0](LICENSE), like Vita3K.

## Legal

This project is not affiliated with Sony Interactive Entertainment, Naughty Dog or Bend Studio.
UNCHARTED is a trademark of Sony Interactive Entertainment LLC. No game code or assets are included;
use your own legally obtained copy of the game.
