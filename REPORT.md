# airplay-yt — Build & Protocol Report

Date: 2026-12-10
Status: **Working** — iPhone YouTube cast → mpv on the external monitor, video + audio,
clean decode, smooth playback.

## What was built

A pure-Python (stdlib-only) AirPlay receiver that accepts YouTube app casts
from an iPhone and plays the stream in mpv. No GStreamer, no AirPlay SDK —
the whole session layer is hand-rolled against UxPlay's behavior as ground
truth (captured via `uxplay -hls -d` wire logs).

## Architecture

```
iPhone YouTube app
   │  mDNS discovery (_airplay._tcp + _raop._tcp via avahi-publish-service)
   ▼
server.py :7000 ── ThreadingHTTPServer
   ├─ POST /pair-setup, /pair-verify   → pairing.py (ctypes → libpairing.so,
   │                                     UxPlay's Ed25519/X25519 impl)
   ├─ POST /fp-setup (v3/v2)           → fairplay.py (canned v3 blobs /
   │                                     libfairplay_v2.so for v2)
   ├─ GET /server-info                 → XML plist, features=639 (LEGACY set —
   │                                     critical, see below)
   ├─ GET /info                        → binary plist, full device capabilities
   ├─ POST /reverse                    → 101 PTTH upgrade; socket os.dup()'d
   │                                     into session.reverse_sock (event channel)
   ├─ POST /play                       → kick off FCUP fetch, return 200 at once
   ├─ POST /event (outbound, on reverse sock)  → FCUP playlist requests
   ├─ POST /action (inbound)           → FCUP responses drive the fetch state
   │                                     machine; last response → mpv
   ├─ RTSP verbs (SETUP/RECORD/etc.)   → session negotiation incl. UDP
   │                                     timing ports + NTP-style keepalive
   └─ /rate /scrub /stop /playback-info /set_parameter /getProperty
                                       → player.py → mpv JSON IPC
fcup.py    condensed-URL expansion + master-playlist rewrite
player.py  mpv --fullscreen on external monitor (fs-screen=2), software decode
HLS_DIR=/tmp/airplay-yt-hls, served over a localhost ThreadingHTTPServer
```

## The session, step by step (what the phone actually does)

1. mDNS: resolves `AirPlay-YT._airplay._tcp` AND
   `04D4C447F7F8@AirPlay-YT._raop._tcp`. Both services are required —
   missing `_raop._tcp` made the phone pair but never push video.
2. `POST /pair-verify` (stage 1) → `POST /pair-setup` → `POST /pair-verify`
   (stage 2). The phone opens several connections and re-pairs each one.
   Real Ed25519+X25519 via libpairing.so; device key persisted at
   `/tmp/airplay-yt-pairing-key.pem` so the advertised `pk` is stable.
3. `GET /server-info` — **must return the legacy feature set (639 / 0x27F)
   as an XML plist.** Returning the big AirPlay-2 value (0x527FFEF7, which
   is correct for `/info` and mDNS) steered iOS onto an encrypted
   FairPlay-SAP channel (fp-setup2 → binary blobs, unplayable).
4. `POST /reverse` → `101 Switching Protocols` + `Upgrade: PTTH/1.0`. The
   socket becomes a server-initiated request channel; the handler must
   close its own fd after dup (a leaked reader eats the responses).
5. `POST /play` with plist `Content-Location: mlhls://localhost/master.m3u8`
   — a *phone-hosted* pseudo-URL. Must be resolved via FCUP.
6. FCUP: server sends `POST /event` requests on the reverse socket; phone
   ACKs each with an empty 200 there, and delivers each payload as
   `POST /action` (`type=unhandledURLResponse`, `FCUP_Response_Data`) on the
   main channel. `/play` must return immediately — the fetch is entirely
   `/action`-driven. We fetch master → pick best ≤1080p variant + audio
   rendition → fetch both media playlists → expand → write
   master/video/audio.m3u8 → launch mpv.
7. `#YT-EXT-CONDENSED-URL`: media playlists use YouTube's compressed format —
   header line carries `BASE-URI`, `PARAMS="govp,gosq"` (audio: `goap,gosq`),
   `PREFIX="s/"`; a segment line `s/A/B` expands to
   `BASE-URI/govp/A/gosq/B`. Expansion verified: URLs return HTTP 200 from
   googlevideo.
8. Ongoing: `GET /playback-info` ~1/s (real plist from mpv IPC), `/rate`,
   `/scrub`, `SET_PARAMETER` (volume dB), `POST /action` heartbeats,
   `TEARDOWN` to end.

Parallel RAOP path: `fp-setup → SETUP (timingProtocol/timingPort) → /info →
GET_PARAMETER(volume) → RECORD` on a separate RTSP connection. After RECORD
the receiver must poll the phone's `timingPort` with 32-byte NTP packets
(`0x80 0xd2 0x00 0x07`, timestamps in **NTP 1900 epoch** — sending Unix time
caused ~5s session teardown). `Audio-Jack-Status`/`Audio-Latency` headers on
RTSP responses match UxPlay.

## Debugging findings that mattered

| Symptom | Root cause | Fix |
|---|---|---|
| Phone pairs, never sends /play | `/server-info` advertised AirPlay-2 features → encrypted channel | Return `features=639` XML plist |
| FCUP GET returns 0 bytes | Leaked request-handler reader on the dup'd reverse socket | `os.close(rfile.fileno())` after upgrade |
| FCUP fetch times out | Responses arrive via `POST /action`, not on the reverse socket | `/action` → `_fcup_pending` state machine |
| Teardown ~5s after RECORD | Timing requests used Unix epoch | NTP 1900 epoch (`+2208988800`) |
| "Video broken into clips", no audio | ffmpeg: `https://` segments inside a `file://` m3u8 violate the `file,crypto,data` whitelist; `protocol_whitelist` does NOT propagate to nested segment opens | Serve HLS_DIR over localhost HTTP |
| `not in allowed_segment_extensions` | YT segment URLs are extensionless | `--demuxer-lavf-o=extension_picky=0` (note: `-allowed_extensions ALL` does not work on ffmpeg 8) |
| Blocky/pixelated video | NVIDIA NVDEC VP9 hw decode corruption | `--hwdec=no` (software decode handles 1080p60 VP9 easily) |
| Per-segment stutter | No readahead on segment fetch | `--demuxer-max-bytes=1GiB --demuxer-readahead-secs=60` |

## mpv launch line (final)

```
mpv --fullscreen --fs-screen=2
    --input-ipc-server=/tmp/airplay-yt-mpv.sock
    --cache=yes --demuxer-max-bytes=1GiB --demuxer-readahead-secs=60
    --demuxer-lavf-o=extension_picky=0
    --hwdec=no --really-quiet
    http://127.0.0.1:<hls-port>/master.m3u8
```

Result on wire: `vid=1` (vp9/h264 up to 1080p60) + `aid=1` (aac 2ch)
attached, ~450s demuxer cache, 0 dropped frames.

## Tests

26 passing: plist round-trips, condensed-URL expansion, master rewrite,
FCUP state machine, pairing handlers, RTSP endpoint coverage, player
guards, end-to-end `/reverse`→`/play`→`/action`→mpv flow.

## Known gaps / future work

- Live/DVR playlists are fetched once, not refreshed.
- RAOP audio streaming (ALAC type-96 stream) is negotiated but discarded —
  adding it would give music-app support. `ekey`/`eiv` are captured at SETUP.
- `/fp-setup2` returns a stub 200 (UxPlay itself returns 421 — even the
  reference implementation can't serve that channel).
- `timing: timed out` log noise: the phone never answers our NTP polls, but
  the session no longer depends on it.
- mpv keeps playing if the phone disconnects mid-video (by design).
