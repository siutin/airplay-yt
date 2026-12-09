# airplay-yt

Minimal AirPlay-video receiver for iOS → mpv playback on the PC.

The iOS YouTube app's cast button talks AirPlay (the video-push protocol):
it hands the receiver an HLS playlist and drives playback over simple HTTP
(`/play`, `/rate`, `/scrub`, `/playback-info`). This project implements just
that control surface and plays the actual media in **mpv** — no GStreamer,
no NVIDIA `nvcodec` segfaults, no green frames. Protocol details were cribbed
from UxPlay (`lib/http_handlers.h`, `lib/fcup_request.h`).

## Layout

    airplay_yt/
      server.py      HTTP endpoints + /reverse PTTH channel hijack
      fcup.py        FCUP playlist fetch + variant selection
      player.py      mpv launch (fullscreen on external monitor, fs-screen=2) + JSON IPC
      discovery.py   avahi-publish-service (_airplay._tcp)
      plistio.py     binary/XML plist helpers
    tests/           pytest suite (protocol parsing, handlers, player, flow)
    run.sh           entry point — advertises "AirPlay-YT" and serves :7000

## Run

    ./run.sh          # add -v for debug logging

On the iPhone: YouTube app → cast icon → **AirPlay-YT** → play a video.
The phone's scrub bar / pause should drive mpv on the external monitor.

## How it works

1. Phone does `POST /reverse` (PTTH upgrade) — we keep the hijacked socket.
2. Phone `POST /play` with a binary plist:
   - `Content-Location: https://...` (Safari) → handed straight to mpv.
   - `Content-Location: mlhls://.../master.m3u8` (YouTube) → we send
     `POST /event` FCUP requests on the reverse socket to pull the master +
     chosen media playlist (≤1080p, highest bandwidth) off the phone,
     expand to local m3u8 files, and point mpv at them. Segments are real
     `googlevideo.com` URLs fetched directly by mpv/ffmpeg.
3. `GET /playback-info` ← mpv `time-pos`/`duration`; `/rate` ↔ mpv `pause`;
   `/scrub` ↔ mpv `seek absolute`; `/stop` ↔ mpv `quit`.

## Tests

    python3 -m pytest tests/ -q

## Status / known gaps

- Pairing/crypto endpoints (`/pair-setup`, `/pair-verify`, `/fp-setup`) are
  stubbed — fine if iOS uses plain video-push (it did against UxPlay).
- Live/DVR playlists aren't refreshed after the initial fetch.
- Playlists are fetched once up-front; a long video mid-way is fine,
  a phone-disconnect mid-video leaves mpv playing (by design).
