# airplay-yt

Python-stdlib AirPlay 1 receiver that plays iPhone YouTube-app casts in mpv.
Published at https://github.com/siutin/airplay-yt under GPL-3.0 (ships
UxPlay-derived binaries — see NOTICE).

## Commits

- Do NOT add `Generated with ` / `Co-Authored-By` trailers — the user
  wants plain commit messages (message body explains the "why").

## Test / verify

- Test suite: `python3 -m pytest tests/` (run from repo root)
- mpv IPC socket: `/tmp/airplay-yt-mpv.sock` — e.g.
  `echo '{"command":["get_property","time-pos"]}' | socat - /tmp/airplay-yt-mpv.sock`
- Gotcha: `pkill -f <pattern>` self-matches if the pattern text appears in
  your own command line — use explicit PIDs.

## Service

- Runs as systemd user service `airplay-yt.service`
  (unit: `contrib/airplay-yt.service`, installed to
  `~/.config/systemd/user/`); currently runs with `-v` (DEBUG logging).
- Logs: `journalctl --user -u airplay-yt -f`
- User config: `~/.config/airplay-yt/config.json`
- Local HLS staging dir: `/tmp/airplay-yt-hls`
