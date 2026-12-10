# airplay-yt

Pure-Python (stdlib-only) AirPlay receiver: cast a video from the iPhone
YouTube app and it plays fullscreen in **mpv** on the external monitor.
No GStreamer, no AirPlay SDK — the session layer was hand-rolled against
UxPlay's wire behavior. See `REPORT.md` for the full protocol write-up.

## Requirements

- **Linux, Wayland** — developed and tested on GNOME Wayland only.
  `avahi-publish-service` (mDNS) and the systemd unit are Linux-specific,
  and mpv screen selection (`fs-screen` indices) is Wayland/X11
  dependent. Other platforms / sessions are untested.
- `python3` (stdlib only), `mpv`, `avahi-utils`
  (`avahi-publish-service`)
- iPhone YouTube app on the same LAN

## Layout

    airplay_yt/
      server.py      AirPlay HTTP + RTSP endpoints, /reverse PTTH channel,
                     /action FCUP delivery, UDP timing sync
      pairing.py     Ed25519/X25519 pairing via libpairing.so (ctypes)
      fairplay.py    /fp-setup v3 canned replies + v2 via libfairplay_v2.so
      fcup.py        playlist fetch state machine, #YT-EXT-CONDENSED-URL
                     expansion, master-playlist rewrite
      player.py      mpv launch + JSON IPC (pause/seek/volume)
      discovery.py   avahi-publish-service for _airplay._tcp + _raop._tcp
      plistio.py     binary/XML plist helpers
    libpairing.so, libfairplay_v2.so   vendored from UxPlay sources
    tests/           pytest suite
    run.sh           advertises "AirPlay-YT" and serves :7000

## Run

As a systemd user service (starts/stops with the graphical session,
logs to journald):

    cp contrib/airplay-yt.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now airplay-yt
    journalctl --user -u airplay-yt -f   # logs

Or manually:

    ./run.sh          # add -v for debug logging

## Config

`~/.config/airplay-yt/config.json` (created with defaults on first run):

    {
      "player": {
        "mode": "fullscreen",        // "fullscreen" | "maximized" | "windowed"
        "screen": "HDMI-1",          // mpv output name (HDMI-1 = external monitor)
        "window_scale": 2.0,         // windowed: 2x video size
        "window_geometry": null      // windowed: "+X+Y" position (X11)
      },
      "subtitles": {
        "preferred_languages": []        // first match wins; empty = as-is
      }
    }

`screen` is a Wayland/X11 output name like `HDMI-1` (see `xrandr`, or
mpv's `display-names` property), passed to `--screen-name`/
`--fs-screen-name`. Integer indices and the `all`/`current` keywords
also work — they go to `--screen`/`--fs-screen` — but indices shift
with the compositor's enumeration order, so names are preferred.

Subtitle renditions in the master are passed through with their real
`https://` timedtext URIs (no FCUP needed); the first rendition matching
`preferred_languages` is forced `DEFAULT=YES` so mpv auto-enables it —
`cht`/`chs` mean traditional/simplified Chinese. Others stay selectable
(`j`/`v` in mpv cycles tracks). The audio rendition is picked the same
way — the `DEFAULT=YES` one — so YouTube's auto-dubbed tracks don't
override the original audio.

In `windowed` mode the last window position/scale/screen is captured on
quit and written back, so the next cast opens where you left it.

On the iPhone: YouTube app → cast icon → **AirPlay & Bluetooth devices** →
**AirPlay-YT** → play a video. The phone's scrub bar / pause / volume drive
mpv. (Picking it from Control Center audio gives an audio-only session —
use the cast button inside YouTube.)

## How it works

1. Phone pairs (`/pair-verify` ×2 + `/pair-setup`), then `GET /server-info`
   — which must report the legacy feature set (`639`), or iOS escalates to
   an encrypted FairPlay channel we can't serve.
2. `POST /reverse` (PTTH upgrade) gives us a server→phone request channel.
3. `POST /play` carries `Content-Location: mlhls://localhost/master.m3u8`
   — a phone-hosted URL fetched via FCUP: we send `POST /event` requests on
   the reverse socket, the phone delivers each playlist via `POST /action`.
4. We pick the best ≤1080p variant + audio rendition, expand YouTube's
   `#YT-EXT-CONDENSED-URL` segments into real `googlevideo.com` URLs, write
   `master.m3u8`/`video.m3u8`/`audio.m3u8` under `/tmp/airplay-yt-hls`, and
   serve them over localhost HTTP to mpv (ffmpeg rejects https segments
   nested in `file://` playlists — hence the HTTP hop).
5. `/playback-info`, `/rate`, `/scrub`, `/stop`, volume — all proxied to
   mpv over its JSON IPC socket.

## Tests

    python3 -m pytest tests/ -q

## Status / known gaps

- Live/DVR playlists aren't refreshed after the initial fetch.
- Ad items play through like normal items — instant skipping doesn't
  work: the phone rejects a fake end-of-item report and retries the
  item instead of advancing its queue.
- The RAOP audio stream (ALAC) is negotiated but discarded — audio in
  YouTube casts arrives via HLS, which is handled.
- `/fp-setup2` is a stub 200 (UxPlay itself returns 421 there).
- mpv keeps playing if the phone disconnects mid-video (by design).

## License

GPL-3.0-or-later — see `LICENSE`. This project ships components derived
from UxPlay (GPL-3.0): the vendored `libpairing.so` / `libfairplay_v2.so`
and `airplay_yt/fairplay.py` (a port of `fairplay_playfair.c`). See
`NOTICE` for attribution and provenance.

## Building the vendored libraries

To rebuild the `.so`s (e.g. for a different arch or UxPlay version),
clone UxPlay and compile the pairing + FairPlay objects into shared
libs:

    git clone https://github.com/FDH2/UxPlay
    gcc -shared -fPIC -O2 -o libpairing.so \
        UxPlay/lib/pairing.c UxPlay/lib/crypto.c UxPlay/lib/srp.c \
        -lssl -lcrypto
    # libfairplay_v2.so wraps UxPlay's playfair-derived sources with the
    # fairplay_v2_* entry points used by fairplay.py (see pairing.py /
    # fairplay.py for the exact exported API).
