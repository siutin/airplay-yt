"""mpv lifecycle + JSON IPC control.

One persistent mpv instance: launched with --idle and reused for every
cast via `loadfile ... replace`. If the IPC socket is already alive
(e.g. mpv survived a server restart), we attach to it instead of
spawning another process — so there is never more than one mpv.
"""
import json
import logging
import os
import socket
import subprocess
import time

log = logging.getLogger("airplay-yt")

SOCK = "/tmp/airplay-yt-mpv.sock"
FS_SCREEN = "HDMI-1"  # mpv fs-screen-name: external monitor on this machine


class MpvPlayer:
    def __init__(self, fs_screen=FS_SCREEN, sock=SOCK, cfg=None):
        """cfg: the "player" section of config (mode/screen/window_scale/
        window_geometry). fs_screen is used if cfg has no "screen"."""
        self.cfg = dict(cfg or {})
        self.cfg.setdefault("mode", "fullscreen")
        self.cfg.setdefault("screen", fs_screen)
        self.cfg.setdefault("window_scale", 2.0)
        self.cfg.setdefault("window_geometry", None)
        self.fs_screen = self.cfg["screen"]
        self.sock = sock
        self.proc = None
        self.on_quit = None  # called after window state is captured

    def _screen_arg(self, index_flag, name_flag):
        """--screen/--fs-screen take an index or keyword (all|current);
        output names like "HDMI-1" go to --screen-name/--fs-screen-name."""
        s = str(self.cfg["screen"])
        flag = index_flag if s in ("all", "current", "default") or \
            s.lstrip("-").isdigit() else name_flag
        return f"--{flag}={s}"

    def _window_args(self):
        """mpv argv fragment for the configured window mode."""
        mode = self.cfg["mode"]
        if mode == "fullscreen":
            return ["--fullscreen",
                    self._screen_arg("fs-screen", "fs-screen-name")]
        if mode == "maximized":
            return ["--window-maximized",
                    self._screen_arg("screen", "screen-name")]
        if mode == "windowed":
            argv = [self._screen_arg("screen", "screen-name"),
                    f"--window-scale={self.cfg['window_scale']}"]
            if self.cfg["window_geometry"]:
                argv.append(f"--geometry={self.cfg['window_geometry']}")
            return argv
        raise ValueError(f"player.mode must be fullscreen|maximized|windowed"
                         f", got {mode!r}")

    def _capture_window_state(self):
        """Best-effort: save the window's last placement into cfg."""
        try:
            x = self._ipc("get_property", "window-x").get("data")
            y = self._ipc("get_property", "window-y").get("data")
            scale = self._ipc("get_property", "current-window-scale")
            scale = scale.get("data")
            screen = self._ipc("get_property", "screen").get("data")
        except OSError:
            return
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            self.cfg["window_geometry"] = f"+{int(x)}+{int(y)}"
        if isinstance(scale, (int, float)) and scale > 0:
            self.cfg["window_scale"] = scale
        if screen:
            self.cfg["screen"] = str(screen)

    # -- lifecycle -----------------------------------------------------
    def running(self):
        """An mpv instance is usable if its IPC socket answers."""
        try:
            return self._ipc("get_property", "mpv-version") \
                .get("error") == "success"
        except OSError:
            return False

    def ensure(self):
        """Make sure a usable mpv exists; attach or launch. Returns bool."""
        try:
            if self._ipc("get_property", "mpv-version") \
                    .get("error") == "success":
                return True          # attach to the persistent instance
        except OSError:
            pass
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        argv = [
            "mpv", "--idle=yes", *self._window_args(),
            # keep the window (and its screen) alive between queue items —
            # otherwise it closes at every stop/item end and reopens
            "--force-window=immediate",
            f"--input-ipc-server={self.sock}",
            "--ytdl-format=bestvideo[height<=?1080]+bestaudio/best",
            # HLS is per-segment HTTPS requests — cache aggressively so
            # fetch latency doesn't stutter playback
            "--cache=yes", "--demuxer-max-bytes=1GiB",
            "--demuxer-readahead-secs=60",
            # expanded YT segments have no file extension
            "--demuxer-lavf-o=extension_picky=0",
            "--hwdec=no", "--really-quiet",
        ]
        self.proc = subprocess.Popen(argv)
        for _ in range(50):           # wait for the IPC socket
            try:
                if self._ipc("get_property", "mpv-version") \
                        .get("error") == "success":
                    return True
            except OSError:
                pass
            time.sleep(0.1)
        log.error("mpv did not bring up its IPC socket")
        return False

    def play(self, url, start=0.0):
        """Load url into the persistent mpv instance."""
        if not self.ensure():
            return {"error": "mpv unavailable"}
        # start via loadfile options — a separate seek races demux open
        # and gets discarded, restarting the video at 0
        resp = self._ipc("loadfile", url, "replace", -1,
                         {"start": f"+{start}"} if start else {})
        return {"launched": url, "resp": resp.get("error")}

    def stop(self):
        if self.running() and self.cfg["mode"] == "windowed":
            self._capture_window_state()
            if self.on_quit:
                self.on_quit()
        try:
            # "stop" unloads the file and returns mpv to idle — the
            # instance (and its window state) survives for the next cast.
            return self._ipc("stop")
        except OSError:
            return {"error": "not running"}

    def quit(self):
        """Shut mpv down entirely — window included. ensure() respawns
        it on the next play()."""
        if self.running():
            try:
                self._ipc("quit")
            except OSError:
                pass
        self.proc = None

    # -- transport controls --------------------------------------------
    def pause(self, paused):
        if not self.running():
            return {"error": "not running"}
        try:
            return self._ipc("set_property", "pause", bool(paused))
        except OSError:
            return {"error": "ipc failed"}

    def seek(self, position):
        if not self.running():
            return {"error": "not running"}
        try:
            return self._ipc("seek", float(position), "absolute")
        except OSError:
            return {"error": "ipc failed"}

    def volume(self):
        """Current volume in AirPlay dB scale (-30..0)."""
        if not self.running():
            return 0.0
        try:
            v = self._ipc("get_property", "volume").get("data")
        except OSError:
            v = None
        if v is None:
            return 0.0
        return v / 100.0 * 30.0 - 30.0

    def set_volume(self, vol):
        if not self.running():
            return {"error": "not running"}
        # AirPlay volume is a float where 0.0 = full, -30 = mute;
        # map to mpv's 0-100 scale.
        pct = max(0.0, min(100.0, (vol + 30.0) / 30.0 * 100.0))
        try:
            return self._ipc("set_property", "volume", pct)
        except OSError:
            return {"error": "ipc failed"}

    def status(self):
        if not self.running():
            return None
        try:
            path = self._ipc("get_property", "path").get("data")
            if not path:
                return None    # idle — no file loaded
            return {
                "path": path,
                "position": self._ipc("get_property", "time-pos").get("data"),
                "duration": self._ipc("get_property", "duration").get("data"),
                "paused": self._ipc("get_property", "pause").get("data"),
                "eof": self._ipc("get_property", "eof-reached").get("data"),
                "title": self._ipc("get_property", "media-title").get("data"),
            }
        except OSError:
            return None

    # -- ipc ------------------------------------------------------------
    def _ipc(self, *command):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(2)
        s.connect(self.sock)
        s.sendall((json.dumps({"command": list(command)}) + "\n").encode())
        data = b""
        try:
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        finally:
            s.close()
        for line in data.splitlines():
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "error" in msg:
                return msg
        return {}
