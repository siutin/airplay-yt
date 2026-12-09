# Issue: video may not auto-resume cleanly after a YouTube ad break

Status: **resolved** (2026-12-10) — root cause was FCUP request
starvation, not a stop/play race.
Reported: 2026-12-10

## Symptom

After a YouTube ad finishes, the main video does not appear to resume
automatically on the receiver.

## What the log shows (2026-12-10 04:55–04:56, /tmp/airplay-yt.log)

The phone's actual behavior across an ad break:

1. `POST /stop` — main video stops (ad starts)
2. `POST /play` — a *new* mlhls playlist for the **ad itself**
   (low-res itag, e.g. 232; may include `xtags/...dubbed-audio` variants)
3. `POST /stop` again when the ad ends
4. `POST /play` — the main video's playlist again, fresh FCUP fetch
   (`Start-Position-Seconds` should carry the resume offset)

In the captured run this sequence DID work — mpv `loadfile`'d the new
playlist and playback continued. The reported stall may be one of:

- The ~2s gap between `/stop` and the re-`/play` looks like a freeze.
- `Start-Position-Seconds` on the post-ad `/play` may be dropped or
  misapplied — video would restart from 0 or wrong position.
- mpv window state (`fullscreen`, `ontop`, fs-screen) may be lost after
  `loadfile ... replace` into the idle instance.
- Timing race: `/stop` (→ mpv `stop`) can land *after* the next `/play`
  FCUP responses start arriving; a late `stop` would unload the freshly
  loaded file. This is the most plausible real bug — the phone pipelines
  stop+play quickly and our handlers run on different threads
  (ThreadingHTTPServer).

## Repro

Cast a monetized YouTube video, wait for a mid-roll ad, observe whether
playback resumes on the external monitor after the ad.

## Resolution

Confirmed working 2026-12-10: ad played, main video auto-resumed after.

The likely actual root cause: FCUP request starvation. An early subtitle
implementation FCUP-fetched ~8 language playlists per play; the extra
burst of `/event` requests meant some responses never arrived, so
`_fcup_finish` never ran and the session stalled — which would have
hit the ad→resume `/play` hardest (two plays back-to-back). Once
subtitle renditions were kept as their native https:// URIs (fetched by
mpv directly, commit `e5d9f0a`), FCUP went back to 3 requests per play
and the ad/resume flow works.

Remaining watch-items (only if the symptom reappears):

- stop/play ordering: `/stop` and the next `/play` run on different
  threads; a late `stop` could unload a freshly-loaded file. Serialize
  on the session if ever observed.
- `Start-Position-Seconds` is passed through to `player.play(start=)`
  but the post-loadfile `seek` may race the new file loading.
