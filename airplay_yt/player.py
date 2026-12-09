"""mpv lifecycle + JSON IPC control."""
import json
import os
import socket
import subprocess

SOCK = "/tmp/airplay-yt-mpv.sock"
FS_SCREEN = "2"  # mpv fs-screen index for external monitor on this machine


class MpvPlayer:
    def __init__(self, fs_screen=FS_SCREEN, sock=SOCK):
        self.fs_screen = fs_screen
        self.sock = sock
        self.proc = None

    # -- lifecycle -----------------------------------------------------
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def play(self, url, start=0.0):
        """Play url in a fullscreen mpv window on the target screen."""
        if self.running():
            return self._ipc("loadfile", url, "replace")
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        argv = [
            "mpv", "--fullscreen", f"--fs-screen={self.fs_screen}",
            f"--input-ipc-server={self.sock}",
            "--ytdl-format=bestvideo[height<=?1080]+bestaudio/best",
            # HLS is per-segment HTTPS requests — cache aggressively so
            # fetch latency doesn't stutter playback
            "--cache=yes", "--demuxer-max-bytes=1GiB",
            "--demuxer-readahead-secs=60",
            # expanded YT segments have no file extension
            "--demuxer-lavf-o=extension_picky=0",
            "--hwdec=auto-safe", "--really-quiet",
        ]
        if start:
            argv.append(f"--start=+{float(start)}")
        argv.append(url)
        self.proc = subprocess.Popen(argv)
        return {"launched": url}

    def stop(self):
        try:
            return self._ipc("quit")
        except OSError:
            return {"error": "not running"}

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
            return {
                "position": self._ipc("get_property", "time-pos").get("data"),
                "duration": self._ipc("get_property", "duration").get("data"),
                "paused": self._ipc("get_property", "pause").get("data"),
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
