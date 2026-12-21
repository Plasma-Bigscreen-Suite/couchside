# Couchside

A TV-first [Music Assistant](https://music-assistant.io) app for **KDE Plasma Bigscreen**.
It turns the TV into a Music Assistant speaker (through a bundled
[Sendspin](https://www.sendspin-audio.com) client) and a remote-friendly player.

Status: **Phase 8** (all phases): connect, bundled speaker, Now Playing (blurred artwork,
progress, shuffle, repeat, volume, synced lyrics, a beat pulse, party mode), search with
recently played/added, the queue, the speaker and group picker, guest mode, admin access,
in-app updates and Sendspin settings (see [Agents.md](Agents.md) and the [design](docs/superpowers/specs/2026-11-10-couchside-design.md)).

## Install (on the Bigscreen TV)

Couchside ships as a Flatpak, published as a signed repo on GitHub Pages. Everything
installs per-user; no `sudo` needed.

```bash
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user https://plasma-bigscreen-suite.github.io/couchside/couchside.flatpakref
```

A **Couchside** tile appears on the Bigscreen home screen. Installed this way, the app
updates itself from Settings (see [Update](#update)). x86_64 only for now.

To build it yourself instead: `git clone <this repo> ~/couchside && ~/couchside/scripts/install.sh`
(installs the build tools from Flathub, builds and installs; such a build doesn't get
in-app updates).

On first launch Couchside:

- starts its bundled Sendspin player ("Living Room TV") and asks the desktop to
  start it at every login, so the TV stays available in Music Assistant even when
  the app is closed;
- shows the **Connect to Music Assistant** page.

## Configure

1. In the Music Assistant web app, open **Settings → your profile → Long-lived
   access tokens** and create a token.
2. On the TV, enter it on the Connect page (OK opens the on-screen keyboard).
   Leave **Server address** empty to find the server automatically (mDNS), or type
   an address such as `192.0.2.3` (`http://` and port `8095` are added).

The token is bound to the address of the server it was used with. If that server stops
answering and discovery finds Music Assistant at another address, Couchside does not send
the token there on its own: it asks on screen, naming both addresses. **Use this address**
moves the token to the new address; **Not now** (or Back) sends nothing and is not asked
again for that address until the app restarts. A typed **Server address** always wins and
takes the token with it. Installs from before this ask once, about the first server found.

If Music Assistant asks to pair the TV, the pairing code is shown in large text
on screen. Enter it in Music Assistant.

Settings live in the Flatpak's sandbox:

| What | Where |
|------|-------|
| App settings | `~/.var/app/io.github.shreyasajj.Couchside/config/couchside/settings.json` |
| MA token (0600) | `~/.var/app/io.github.shreyasajj.Couchside/config/couchside/token` |
| The token's server address (0600) | `~/.var/app/io.github.shreyasajj.Couchside/config/couchside/token_server.json` |
| Sendspin settings + identity | `~/.var/app/io.github.shreyasajj.Couchside/config/sendspin/` |
| Sendspin log | `~/.var/app/io.github.shreyasajj.Couchside/.local/state/couchside/sendspin.log` |
| Login autostart | `~/.config/autostart/io.github.shreyasajj.Couchside.desktop` (created by the Background portal) |

## Run

From the Couchside tile, or `flatpak run io.github.shreyasajj.Couchside`.

**Getting around.** A bar across the top of every screen has the tabs — Now Playing,
Search, Queue — and, on the right, the speaker in use (opens
Speakers) and Settings. Up from the top of any screen reaches the bar; Left/Right
move along it, OK opens, Down goes back to where you were. Back goes to Now Playing (from
the Visualizer, Speakers, Guests or Settings: to the tab you came from); on Now Playing it asks before
exiting.

**Now Playing.** The cover, the song, its progress, and one row of controls: shuffle,
guest mode, previous, play/pause, next, volume, lyrics, visualizer, party. Left/Right move along the row, OK
activates. On the volume button, OK opens a volume bar: Left/Right change it by 5, OK or
Back closes it. **Up Next** (top right) lists the next songs; OK on it opens the Queue.
Media keys (play/pause, next, previous) work anywhere.

**Party.** The Party button on Now Playing hides the top bar and the buttons and keeps the
music on screen: the song (or the lyrics, if they're on), Up Next, the progress bar and
the guest QR, with the visualizer picture moving behind. Any key on the remote (or Back)
brings the controls back; play/pause, next, previous and volume keys keep working while
they're hidden.

**Lyrics.** The Lyrics button on Now Playing moves the song into the top-left corner
(a small cover with the title and artist, floating gently) and puts its time-synced lyrics
across the screen: the line being sung large and in colour a third of the way down, the
lines coming up below it brighter than the ones already sung, scrolling with the music. Up
Next shrinks to the next song (with who added it) in the top-right corner and the controls
(volume too) stay at the bottom. The visualizer moves behind the words, dimmed, with its edge lights at
full strength (Settings → Lyrics → Visualizer behind the lyrics; off shows the blurred
cover). The button again brings the cover back; the choice is remembered. Songs without
synced lyrics say so. Lyrics come from the
track's own metadata in Music Assistant when present, otherwise from
[LRCLIB](https://lrclib.net) (Couchside sends the song's title, first artist, album and
length — nothing else).

Settings → **Lyrics**:

| Setting | Choices (default first) |
|---|---|
| Show lyrics | On / Off |
| Size | Medium / Large / Small |
| Language | **Romanized** (other scripts — Gurmukhi, Devanagari, Cyrillic, Hangul… — written in English letters) / **Original** (as sung) / **English only** (songs not sung in English show the artwork) |
| English underneath | Off / On — a translation under each line, only for songs not in English |
| Translation service | **Google** (no setup; unofficial, may stop working) / **DeepL** (free API key from deepl.com/pro-api, stored like the MA token) / **LibreTranslate** (your own server's address) |

With English underneath on, the playing song's lyrics are sent to the chosen service.
Romanization is rule-based and approximate (Japanese kanji get Chinese readings).

**Guest mode.** The **Guest mode** button on Now Playing (or Settings → Guest mode → On) shows a QR code
on a white card (with your caption): in the bottom-right corner on Now Playing (it stays
there in Party), in the top-right corner on the other screens. OK on the
card (or on the button, now called **Guests**) opens the guest list, where guest mode is
also turned off. Guests scan it, enter a name, and can search and add songs,
skip the playing song and boost one of their own songs to play next, within the limits
you set (skips and boosts per guest, songs waiting per guest, wait between adds). Their
songs play first come, first served, right after the current song (ahead of Music
Assistant's autoplay suggestions); the TV shows "Added by <name>". Guests can't change
volume, shuffle, reorder, remove others' songs or switch speakers. Turning guest mode off
and on makes a new QR code (old links stop working); guest mode is off when the app
starts.

**Admins.** While guest mode is on, the QR card (or Settings → Guest mode → **Guests and
admins**) opens the list of guests who joined. Make someone an admin either way:

- **Admin code:** "Show an admin code" puts a 6-digit code on the TV. On their phone the
  guest taps "Have an admin code from the host?" and enters it. It works once, for 10
  minutes; Back cancels it. Each phone gets 3 tries, and 20 wrong tries in all cancel it.
- **Promote:** OK on a guest → Make admin.

Admins see an Admin panel on the guest page: skip without limits, add without limits,
move any song up or down, play it next, remove it, shuffle, volume, and which speaker
plays ("Control" switches the speaker the TV controls; "Move music" moves the queue
there). They can give a guest their skips and boosts back, or remove a guest from the
party, but can't change other admins. From the TV you can do all of that to anyone and
remove admin at any time. Admin belongs to the phone (it survives reloads) until you
remove it or guest mode ends. A removed guest can't rejoin from that phone until guest mode
restarts (on your network, not from a private tab either); their songs stay in the queue.
Behind a reverse proxy every phone shares the proxy's address, so a determined guest can
rejoin from a new browser there.

**Auto-play playlists.** While guest mode is on, Couchside can keep the music going from
playlists you choose. When no guest song is waiting after the current one, the TV queues one
song from those playlists, so guests' songs always play first. Only admins manage the list,
from the Auto-play section of their phone's Admin panel: paste a playlist link or search by
name, then tap Add (up to 10 playlists; Remove takes one off). It works with any service you
have set up in Music Assistant, and only runs while guest mode is on.

The guest page is served by Couchside on port **8780** of this TV (plain HTTP on your
network); change it in Settings → Guests → **Guest page port** if something else uses it.
(It used to be 8765, which Bigscreen Bridge now uses.) For HTTPS or access from outside, put a reverse proxy in front of it and set
**Guest page public URL**; the proxy must pass WebSocket upgrades (`/g/<token>/api/ws`)
— if it doesn't, phones fall back to polling every 3 s.

**Guest Wi-Fi check (optional, off by default).** With Settings → Guest mode → **Guest Wi-Fi
check** on, a phone may join (and keep adding, skipping and boosting) only while the owner's
guest Wi-Fi portal lets it in: Couchside asks the portal's `/auth/lookup` about the phone's
address, with a **Portal lookup token** you save on the TV (only the address and the token are
sent). The portal must have `GUEST_LOOKUP_TOKENS` and `GUEST_LOOKUP_NETWORKS` (including this TV)
set; see [docs/guest-portal.md](docs/guest-portal.md) for the setup on both sides and what it
means. A phone the portal marks elevated is an admin without the code (the host can still revoke
it on the TV), and the name the portal gives is the name the guest joins under; otherwise they type
one as before. The name is only ever text on the TV and the page.

The other screens:

- **Search**: OK on the search box starts typing (Bigscreen's on-screen keyboard opens);
  its Enter, or Back, runs the search and jumps to the results: a row of covers per kind
  (Tracks, Albums, Artists, Playlists, Radio). Up/Down change row, Left/Right move along
  it, OK offers Play now / Play
  next / Add to queue. With nothing typed it shows Recently played and Recently added.
- **Queue**: what is still to play. OK on a song: Play this now, Play next, Move up/down,
  Remove.
- **Speakers**: every speaker and group, which one you control, what each is playing.
  OK on a speaker: Control this speaker, Move the queue here, Sync with the controlled
  speaker / Stop syncing; groups also have Edit members and Delete group. "New group"
  makes a synced group from two or more speakers. Couchside always starts on this TV.

**Visualizer.** The visualizer button on Now Playing opens the Visualizer, which draws the
music full-screen. Left/Right on the row at
the bottom change the picture: **Radial Pulse** (turning spokes that send a ring out on
every beat), **Flow Lines**, **Bars** (the spectrum), **Edge Lights** (the spectrum growing in from
all four edges of the screen over a rim of light; each piece of the edge glows as bright as
its own part of the music is loud, so bass lights up one corner and voices and cymbals
light up further along; the colours run round the frame once every eight beats, so they speed up and slow down with the song's
tempo, and LED strips that follow the screen move with it), or **Off**. The picture chosen here is also
the one behind the lyrics and Party on Now Playing (or pick it in Settings → Visualizer →
**Picture**); with Off they get the blurred cover instead and nothing listens for the beat. Top left: what it listens to (OK
picks another source), **BEAT**, how hard the picture hits on each beat (Left/Right), and
**Colours**: the theme's two colours, the whole rainbow, or a new colour on every beat,
and **Edge lights** (OK switches): the Edge Lights border over Radial, Flow and Bars too. After a few seconds without a key the controls and the top bar fade away;
any key brings them back.

Settings → **Visualizer**:

| Setting | What it does |
|---|---|
| Beat pulse on Now Playing | The cover and a glow behind it move with the beat (on by default) |
| Beat source | **What this TV is playing** (default: the output chosen under This speaker, or the default output), one specific output, or an input such as a microphone |
| Beat intensity | 0–2.4, how hard the Visualizer hits on a beat |
| Colours | Theme colours, Rainbow, or Changes on the beat |
| Edge lights on every picture | The Edge Lights border over the other pictures too (off by default) |
| Picture | Radial Pulse, Flow Lines, Bars, Edge Lights or Off: the Visualizer, and what moves behind the lyrics and Party |

Couchside listens through PipeWire; nothing is recorded or sent anywhere. It listens only
while Now Playing (with the beat pulse on, the lyrics over the visualizer, or Party) or the
Visualizer is on screen and music plays. With another app in front Couchside stops
everything that moves (the visualizer, the floating song card, the progress tick, listening
for the beat) and only stays connected and keeps Sendspin playing; it all starts again
when you come back. A chosen source that is unplugged falls back to what this TV plays.

**Audio output** (Settings → This speaker): where this TV's music comes out. The list
shows **Default**, then every PipeWire output by name (HDMI, analog, …), then the
hardware devices under "Direct (visualizer can't listen)" — those bypass PipeWire, so the
visualizer hears nothing through them. Changing it restarts the speaker for a moment.

**Crossfade** (Settings → This speaker, read from Music Assistant): **Crossfade** on or
off for the speaker in use, its **style** (Music Assistant's default, Standard, or Smart:
beat-matched, picking its own length) and the standard crossfade's **length** (1–15 s,
Left/Right). The length is Music Assistant's own setting for every speaker (the number
Home Assistant shows); the rows hide when Music Assistant can't be reached.

**When something breaks.** A **Something's wrong** button appears next to the name in the
top bar when this TV's speaker keeps stopping or isn't running, when Music Assistant can't
be reached or refuses the token, or when this TV's speaker is missing from Music
Assistant (the last few only after they last 15 seconds, so a short reconnect doesn't
count; after a video app lets go of the speaker, a missing speaker only after a minute:
a speaker that dials Music Assistant is back within seconds, but one that has to be found
over mDNS can take that long). OK on it opens **Logs**: what is wrong, **Restart this TV's speaker**, and the
recent speaker (Sendspin) and Couchside logs (Up/Down scroll). Logs are also in Settings →
This speaker. The app also replaces a speaker supervisor left running from an older
version of the app (it lives on across app updates), so a fix in an update takes effect.

**This TV's speaker is off while a video app is in front.** The speaker is on by default. While a video app
(VacuumTube, Stremio TV, Filmmer) is in front, bigscreen-bridge, which runs outside the
sandbox and can see which app that is, writes `sendspin.hold` next to `sendspin.status`
(`~/.var/app/io.github.shreyasajj.Couchside/.local/state/couchside/`), so Home Assistant
and Music Assistant can't start music on the TV. It is a JSON object with exactly two keys:

```json
{"until": 1797436800.5, "reason": "stremio"}
```

`until` is a Unix time in seconds and `reason` is 1 to 64 printable characters. The bridge
replaces the file in one step to renew the hold and deletes it to release it. The
supervisor (`couchside-sendspin`) reads it every 2 seconds: while `until` is in the future
and at most 120 seconds ahead, it stops the Sendspin daemon and doesn't start it. When the
file is gone, expired, too far ahead or not in that exact shape, the speaker is on again
at once, so a bridge that died leaves the speaker off for two minutes at most. The
supervisor never writes or deletes the file. A held speaker is not a fault: the warning
button stays off, and Now Playing and Logs say "This TV's speaker is off while a video app is in front".

**How the speaker reaches Music Assistant.** When Couchside knows which Music Assistant it
uses (the typed **Server address**, or else the address its token belongs to), the speaker
connects to that server's Sendspin port itself (`ws://HOST:8927/sendspin`, `wss://` when
the address is `https://`) and reconnects by itself whenever the connection drops. After a
video app lets go of the speaker it is back in Music Assistant in about 3 seconds, as the
same player with the same queue. Before, the speaker only listened (on port 8937) and waited
for Music Assistant to find it over mDNS, which took 15 to 45 seconds or more.

If no server is connected to the dialling speaker for 20 seconds (from its start, or from
losing its server), the supervisor restarts it listening, as before, so a Music Assistant
whose Sendspin port is closed or moved still finds it over mDNS. It dials again 5 minutes
later (then after 10, 20, 40 minutes, at most an hour; back to 5 minutes once a dial
connects), right away when the address or the speaker's settings change, and not while a
server is connected to the listening speaker (music may be playing): then it dials at the
next start, such as after a video app. With no address known it listens, as before. Each
switch is a `couchside-sendspin: …` line in the Sendspin log.

Two settings in `settings.json` (no Settings screen control yet) change this:

| Setting | Default | What it does |
|---------|---------|--------------|
| `sendspin_connection` | `"auto"` | `"auto"`: dial when the address is known, listen otherwise; `"listen"`: only ever listen (the old behaviour) |
| `sendspin_server_port` | `8927` | Music Assistant's Sendspin port (the path is always `/sendspin`) |

`sendspin_port` (8937) is the port the speaker listens on when it isn't dialling.

**Watchdog.** While the speaker listens, once Music Assistant has connected to it the
supervisor checks every 2 seconds that it still is (an established connection on the
Sendspin port, from `/proc/net/tcp`). After 60 seconds without one it restarts the daemon,
which announces it again so Music Assistant comes back. If no server connects after that,
the next wait doubles (120 s, 240 s, then 300 s at most) and goes back to 60 s once one
connects. Time held off doesn't count, and nothing happens while the speaker is held.
Right after a hold the first wait is 25 seconds instead of 60 (then doubling as before):
the daemon said goodbye when it was stopped, so Music Assistant returns only if it notices
the new announcement, which it does within about 15 seconds or not at all. A dialling
speaker needs none of this (it reconnects by itself); the supervisor only watches for a
connection to the server's Sendspin port to decide when to fall back to listening.

**`sendspin.status`.** The supervisor keeps a JSON file next to the hold file for the app
and for bigscreen-bridge, rewritten whenever something in it changes:

| Key | Meaning |
|-----|---------|
| `state` | `"running"`, `"restarting"` (the daemon failed and starts again soon), `"held"` or `"stopped"` |
| `exit_code` | the failed daemon's exit code while `restarting`, else `null` |
| `reason` | why it is held (the hold file's `reason`), else `null` |
| `build`, `pid`, `updated` | the supervisor's build, process id, and when the file was written (Unix time) |
| `mode` | while running: `"dial"` (the speaker connects to Music Assistant) or `"listen"` (it waits to be found); `null` otherwise |
| `server` | the Sendspin address dialled (`null` while listening or not running) |
| `connected` | whether a server is connected right now: `true`, `false`, or `null` when that can't be told or the daemon isn't running |

`mode`, `server` and `connected` are new; the other keys are unchanged.

**Screen saver.** While Couchside is the app in front and the speaker it shows is playing, it
asks the desktop not to start the screen saver (an idle inhibition through the desktop
portal, shown as "Music is playing in Couchside"), so Plasma Ambient stays away from Now
Playing. Pausing or stopping the music, switching to another app or quitting lets go at
once; with Couchside closed or in the background, music playing does not hold Ambient off,
as before. Outside Flatpak it falls back to `org.freedesktop.ScreenSaver`; with neither
available it logs one warning and carries on. Plasma applies a new inhibition after about
5 seconds.

**Colours** (Settings → Look): four colour pairs for focus, progress and the visualizer.

**Keyboard on the remote:** just type. On Now Playing, typing opens Search with what you
typed; on Search it goes into the search box; in Settings into the highlighted text box.

Volume keys: Plasma uses the remote's volume keys for the system volume, so they
don't reach Couchside. Use the on-screen volume bar (it sets this TV's volume in Music
Assistant), or unbind Plasma's "Increase/Decrease Volume" shortcuts in System Settings →
Shortcuts to let Couchside handle them.

## Update

Settings → **Updates** shows this build's version and whether a newer one is published
(Flatpak checks in the background). OK on **Update available** installs it, then
restarts Sendspin and the app. When the row says "Up to date", OK (**Check now**) asks
Flatpak to look again and installs a newer build straight away, without waiting for the
next background check. The **Sendspin** row shows the bundled Sendspin version
and the newest on PyPI (checked at launch and daily); new Sendspin versions arrive as
Couchside updates. Settings, the token and Sendspin's identity are kept.

**Installed before December 2026?** The repository moved to the Plasma-Bigscreen-Suite
organisation and its download site moved with it, from `shreyasajj.github.io/couchside` to
`plasma-bigscreen-suite.github.io/couchside`. The old address is gone, so a TV installed
from it no longer finds updates (Settings keeps saying "Up to date"). The app can't repair
this itself: the sandbox only lets it ask Flatpak to update from the remote it was installed
from, not change where that remote points. Run this once on the TV (a terminal or SSH), then
update; the signing key is the same, and settings are kept:

```bash
flatpak remote-modify --user --url=https://plasma-bigscreen-suite.github.io/couchside/repo/ "$(flatpak info --user --show-origin io.github.shreyasajj.Couchside)"
flatpak update --user -y io.github.shreyasajj.Couchside
```

(The remote is named `couchside` when installed from `couchside.flatpakref`, or
`couchside-origin` when installed from the bundle; the command above finds the name.)
From then on updates arrive in Settings again.

Every change merged to `main` that passes CI is released by the CI workflow
(`.github/workflows/ci.yml`, built on the shared workflows of
[shreyasajj/ci](https://github.com/shreyasajj/ci)): the next version comes from the
commit messages since the last `vX.Y.Z` tag (`feat!:` or a `BREAKING CHANGE:` footer a
major, `feat:` a minor, anything else a patch), the
Flatpak is built with that version, signed with the key in the `FLATPAK_GPG_PRIVATE_KEY`
secret, attached to the GitHub release as `Couchside-x86_64.flatpak`, and the signed repo
is deployed to GitHub Pages. Dependabot bumps Sendspin and the other bundled packages in
`flatpak/requirements.txt`; those PRs merge themselves when CI passes, which publishes a
release. The signing key's backup lives outside the repo (`~/.config/couchside-release/`
on the owner's Mac); losing it means TVs must re-add the remote with a new key.

The single-file bundle of the newest release is always at
`https://github.com/Plasma-Bigscreen-Suite/couchside/releases/latest/download/Couchside-x86_64.flatpak`
(install it with `flatpak install --user --bundle Couchside-x86_64.flatpak`; it then updates
from the signed repo). An update that needs a new sandbox permission can't be installed from
Settings: run `flatpak update --user io.github.shreyasajj.Couchside` on the TV once.

**Sendspin speaker** settings: player name (how the TV appears in Music Assistant),
audio output (Default or a device Sendspin reports) and sync delay (to line this TV up
with other speakers). Changes restart the speaker within a couple of seconds.

## Develop

`flatpak run io.github.shreyasajj.Couchside --screen=queue` starts on a screen (`now`,
`search`, `queue`, `visualizer`, `speakers`, `guests`, `settings`, `logs`).
`COUCHSIDE_SHOTS=<dir> pytest tests/integration/test_shell_qml.py` loads the whole UI offscreen and
saves a picture of every screen (blur and glow effects don't draw offscreen). The design
mockup the look follows is in `docs/design/`.

- **Tests** (any machine; PySide6-Essentials comes with the `test` extra):
  `python3.13 -m venv .venv && .venv/bin/pip install -e '.[test]' && QT_QPA_PLATFORM=offscreen .venv/bin/pytest`.
  Three levels, each its own CI job; together they must cover every line of
  `src/couchside` (QML and JavaScript can't be measured; their tests check behaviour):
  `tests/unit` (the Qt-free logic, the JS helpers, the release stamp), `tests/component`
  (the controller, the UI control endpoint, the guest and admin servers, each screen on a
  stand-in controller) and `tests/integration` (the whole app on a fake Music Assistant,
  the real UI, the D-Bus endpoints on a real bus). The run starts a session bus of its own
  (`dbus-daemon`, see `tests/conftest.py`) and never talks to the desktop's.
  - `tests/fake_ma.py` is a small Music Assistant (players, queues, a music catalogue,
    events) that the real connection and controller run on; the `house` fixture in
    `tests/conftest.py` connects the app to it.
  - `tests/integration/test_flows.py`: whole journeys on it — playback controls, search and play,
    the queue, speakers and groups, crossfade, losing the server, settings kept across
    a restart, and guest mode from a phone over HTTP (join, add, boost, skip, admin code,
    admin powers, limits).
  - `tests/component/test_components_qml.py`: each screen on its own with a stand-in controller
    (`tests/qml/FakeApp.qml`) that records calls; good paths and bad ones (empty, odd or
    vanishing data). It also checks every `app.x` the QML uses exists on the controller.
  - `tests/integration/test_buttons_qml.py`: every button on every screen pressed with OK in the
    real UI, and its effect checked. A new button fails the test until it gets a check
    in `BUTTONS`.
  - `tests/integration/test_app.py`: the `couchside` command itself as a process of its own
    (one instance at a time, a whole run from start to quit); the coverage of such processes
    counts too (`[tool.coverage.run] patch` in `pyproject.toml`).
  - `tests/real_library/back_keys.py`: Back, Esc and the mouse's Back button through the real
    window (`App.qml`) and KDE Bigscreen UI's `BackHandler`, and the message `Main.qml` shows when
    the library is missing or doesn't fit. The PyPI wheel can't load Kirigami or the library (two
    Qt builds in one process), so this runs inside the built Flatpak
    (`tests/integration/test_flatpak.py`), or by hand where PySide6 and the library come from the
    same Qt: `python3 tests/real_library/back_keys.py`.
- **Lint** (CI's lint job; a pull request can't merge while it fails):
  `.venv/bin/pip install -e '.[lint]'`, then `ruff check src tests flatpak scripts`
  (`--fix` repairs what it can), `python scripts/lint-qml.py` (qmllint on every screen) and
  `shellcheck scripts/*.sh`. The rules are in `pyproject.toml` under `[tool.ruff]`, each
  one left out with its reason.
- **On the TV:** `scripts/dev-deploy.sh --run` syncs this checkout to the TV over
  SSH (`COUCHSIDE_TV`, default `tv@tv.example`), rebuilds the Flatpak
  (only the app module rebuilds) and starts it on screen.
- **Python deps** for the Flatpak: `flatpak/requirements.in` lists what Couchside uses
  directly; `flatpak/requirements.txt` is the full pinned tree compiled from it with
  pip-compile inside `org.kde.Sdk//6.11` (Python 3.13), which Dependabot keeps up to date
  as a whole. The file list `flatpak/python-deps.json` is generated from it at build time
  (CI, release, install.sh):
  `flatpak run --share=network --filesystem="$PWD" --command=python3 org.kde.Sdk//6.11 flatpak/gen-python-deps.py`

Layout: `src/couchside/core` (Qt-free logic: settings, discovery, MA connection,
player selection), `src/couchside/sendspin` (bundled player helpers),
`src/couchside/ui` (Qt bridge + QML/Kirigami).

## API notes (where reality differed from the spec)

- **Music Assistant token is mandatory.** MA 2.10.9 (schema 65) refuses
  unauthenticated clients (`AuthenticationRequired`); `music-assistant-client`
  sends the token with an `auth` command after connecting.
- **Sendspin client id is a public key.** Since pairing support, Sendspin's
  `client_id` is the base64url public key derived from `identity-daemon.json` in its
  settings dir, not the player name. Couchside reads it there to find its own player
  in MA and matches on ids only (`player_id`, or an `output_protocols[]` id).
  Verified on MA 2.10.9: the Sendspin client is wrapped in a `universal_player`
  (e.g. `upa0dd8b65`) whose `output_protocols[0]` id is the Sendspin client id, so
  the match goes through `output_protocols`.
- **Pause reads as idle.** After pausing a Sendspin player, MA reports
  `playback_state` = `idle`, not `paused`. Play/pause from idle resumes the queue,
  so the button still works; the UI treats anything but `playing` as "show Play".
- **Pairing code is only logged.** `sendspin daemon` writes
  `Pairing required: enter pairing code … on the server.` to its log and nothing
  else; there is no "paired" message. Couchside follows the log and hides the code
  once its player appears in MA.
- **`sendspin daemon` arg order:** the app name must follow `sendspin` directly
  (`sendspin daemon --name X`). The package has no `__main__`, so Couchside calls
  `sendspin.cli:main`.
- **Default port clash.** Sendspin 9.1 listens on 8928 by default. Couchside's copy
  uses **8937** (`sendspin_port` in settings) so it can run beside another
  Sendspin install on the same machine. It only listens when it isn't dialling.
- **Dialling the server.** `sendspin daemon --url ws://HOST:8927/sendspin` connects to
  Music Assistant's Sendspin server instead of listening (`--port` is then unused and
  nothing is announced over mDNS) and retries a lost connection by itself (1 s, doubling
  to 300 s). Music Assistant 2.11.1 takes such a client as the same player as the
  listening one (same id, same queue), since the id comes from the settings dir.
- **MPRIS bus name** is `org.mpris.MediaPlayer2.Sendspin.instance<pid>`, hence the
  `--own-name=org.mpris.MediaPlayer2.Sendspin.*` Flatpak permission.
- **Image proxy sizes.** MA 2.10.9's `/imageproxy/…?size=N` only accepts 256, 512 and
  1024 and answers `400 Bad Request` for anything else; Couchside rounds up.
- **Album palette.** `player.current_media.palette` carries colours extracted from the
  artwork (`background_dark`, `accent`, …); Now Playing tints its background with it.
- **Position.** The queue's `elapsed_time` (+ `elapsed_time_last_updated`, server
  epoch seconds) is more current than the player's; Couchside uses the queue's and
  falls back to `current_media` for sources without an MA queue. Progress ticks locally
  between updates, so the TV and server clocks should both use NTP.
- **Recently added** (`music/recently_added_tracks`) needs schema 101; on MA 2.10.9
  Couchside lists library tracks sorted by `timestamp_added_desc` instead.
- **Groups.** Speakers report `can_group_with`; syncing is `players/set_members` on the
  leader. Named groups use the `sync_group` provider (`players/create_group_player`),
  deleted with `players/remove_group_player`.
- **Event volume.** While music plays MA sends `queue_updated`/`player_updated` several
  times a second; Couchside only rebuilds the queue and speaker lists when their
  contents change, so the remote's focus stays put.
- **Bigscreen keyboard.** It opens on any focused text field and takes the arrow keys,
  and it swallows the first key press after it hides; Couchside only starts editing on
  OK. Run with `--debug-focus` to log focus changes when tracing remote navigation.
- **Lyrics.** `metadata/get_track_lyrics` needs schema 101; on 2.10.9 Couchside reads
  `metadata.lrc_lyrics` of the track (`music/item_by_uri`) and otherwise asks LRCLIB
  (`/api/get` with the first artist — MA joins artists with `/` — then `/api/search` by
  title, matched on length within 3 s). Plain (unsynced) lyrics are not shown.
- **Guest songs and "play next".** MA queues items carry no marker for autoplay
  ("don't stop the music") additions, so guests' songs are added as `next` and moved
  below the other guests' waiting songs; MA inserts `next` after the song already
  buffered for gapless playback, so one song may play first.
- **Volume handed to another control.** When a player's `volume_control` in MA points
  at another entity (as on the test TV), `players/cmd/volume_set` succeeds but the level
  doesn't change; the TV's volume bar and the admins' volume buttons both depend on it.
- **Self-update.** Flatpak's portal (`org.freedesktop.portal.Flatpak`, version 6 on the
  TV) gives an update monitor (`CreateUpdateMonitor`, `UpdateAvailable`, `Progress`,
  `Update`) and `Spawn` with the latest-version flag, so the sandboxed app can update and
  relaunch itself. It only works for an app installed from a remote that gets new
  commits, hence the published repo; a locally built install never sees updates. The
  portal checks the remote on its own schedule.
- **Sendspin options.** `sendspin daemon` has `--audio-device` (index, name prefix or ALSA
  name), `--output-delay-ms`, `--hardware-volume`, `--audio-format` and hooks; Couchside
  exposes the output (by name, since indexes move) and the delay.
- **Beat pulse.** The Flatpak's PulseAudio socket can record the default sink's monitor
  (`PULSE_SOURCE=@DEFAULT_MONITOR@` with PortAudio's `pulse` device), muted or not. An
  FFT of 1024 samples 21 times a second takes ~20 µs each. What cost CPU was QML: 60 fps
  animations redrew the whole 4K screen; the pulse is now computed in Python in 0.05 steps
  at most 20 times a second and QML just shows it.
- **Remote keys.** Back, Esc and the mouse's Back button come from KDE Bigscreen UI's
  `BackHandler` (`org.kde.bigscreen.ui`, built into the Flatpak from the commit the suite pins),
  attached to the window in `App.qml`: wherever focus is, it runs `Shell.goBack()` once per
  press, and a held key acts once. `Shell.qml` keeps its own Back shortcut for when it runs on
  its own (the tests); `App.qml` turns it off. Kirigami's PageRow binds `StandardKey.Back` (the
  remote's Back key) too; a shortcut on that key would take it first, so Couchside disables
  Kirigami's. `Main.qml` uses Qt Quick only: if the window can't be loaded, it says what is
  missing instead of showing nothing. A Python application-wide event filter crashed PySide
  (6.11) on the TV, so that route is not used.
- **Translation APIs.** Google: `translate.googleapis.com/translate_a/single?client=gtx`
  (unofficial). DeepL: `POST /v2/translate` on `api-free.deepl.com` for keys ending in
  `:fx`, `api.deepl.com` otherwise. LibreTranslate: `POST <url>/translate` with a list `q`.
  One request per song; a result with the wrong number of lines is discarded.
- **Flatpak instead of `uv` + systemd** (owner's decision, see design doc):
  Sendspin is bundled and autostarted through the Background portal.

### Bigscreen Bridge UI control

Couchside exposes a local, UI-only session-bus endpoint at
`io.github.shreyasajj.Couchside.Control`, path
`/io/github/shreyasajj/Couchside/Control`, method `Execute(JSON) → JSON`.
The Flatpak manifest grants ownership of that name only. No broad session-bus
permission is required. A D-Bus name lock keeps patched UI launches single-instance;
subsequent launches request focus on the existing UI before exiting.

Requests carry a unique `id` and a `command` (`get_state`, `focus`, `navigate`).
`focus` preserves the current UI. `navigate` accepts `content_type` and
`content_id`: `now_playing` with an empty ID, `search` with a query, or
`track`/`album`/`artist`/`playlist` with a matching Music Assistant URI, for example
`library://album/123`. Items are resolved through the connected MA client before
opening a detail page; navigation never starts playback. Use Music Assistant's
HA integration for playback. Unknown types, disconnected MA, missing content and
navigation failures return explicit errors. Responses echo the request ID;
repeated IDs return a bounded cached response and cannot change the request body.

`get_state` reports readiness, supported content types, MA playback ownership and
the local Sendspin player's MA ID. `view` records the most recent acknowledged
bridge navigation, not subsequent manual remote navigation. Closing the UI leaves
the separately supervised Sendspin process alone.

Local IPC trusts the logged-in Unix user. This endpoint has no remote JavaScript,
shell, URL navigation, token access or playback commands. Network access goes
through Bigscreen Bridge's authenticated API.

### Shared TV text editing

Settings and search use the same TvTextField, based on Qt Quick Controls TextField. It supplies
stable accessible labels and one shared policy for physical-keyboard input and consuming Enter
exactly once; each page retains its own navigation, validation and save/search action. Existing
password echo modes and sensitive-data hints remain in place. This removes repeated editor key
handlers without introducing a new toolkit or changing Music Assistant, Sendspin or settings.
