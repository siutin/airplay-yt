# Issue: video may not auto-resume cleanly after a YouTube ad break

Status: open — suspected, needs a repro + capture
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

## Investigation notes

- Check ordering: does `player.stop()` (from `/stop`) ever execute after
  `player.play()` (from the next `/play` + FCUP finish)? Serialize the
  two on the session (a lock or a monotonic "play generation" counter —
  ignore `stop` if a newer play already superseded it).
- Verify `Start-Position-Seconds` survives the FCUP path through
  `handle_play` → `_fcup_finish` → `player.play(start=...)`.
- Verify the resume seek lands after `loadfile` completes (seek sent
  immediately after loadfile may be applied to the old file or dropped;
  may need `observe`/`wait-for-property` or `loadfile ... options`).
- Check mpv window stays fullscreen/on external monitor after a `loadfile` replace.
