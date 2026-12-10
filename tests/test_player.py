import json
import socket
import threading

from airplay_yt.player import MpvPlayer


def _fake_ipc_server(sock_path, replies):
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(sock_path)
    srv.listen(8)
    received = []

    def loop():
        for resp in replies:
            conn, _ = srv.accept()
            data = b""
            while not data.endswith(b"\n"):
                data += conn.recv(4096)
            received.append(json.loads(data))
            conn.sendall((json.dumps(resp) + "\n").encode())
            conn.close()
        srv.close()

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return received


def test_ipc_command_mapping(tmp_path):
    sock = str(tmp_path / "t.sock")
    # pause() + seek() each do a running() probe then the command,
    # plus the direct get_property = 5 connections
    received = _fake_ipc_server(sock, [{"error": "success"}] * 5)
    p = MpvPlayer(sock=sock)
    p.pause(True)   # running() probe + set_property
    p.seek(42.5)
    __import__("time").sleep(0.2)
    resp = p._ipc("get_property", "time-pos")
    assert resp == {"error": "success"}
    cmds = [r["command"] for r in received]
    assert ["set_property", "pause", True] in cmds
    assert ["seek", 42.5, "absolute"] in cmds


def test_status_none_when_not_running(tmp_path):
    p = MpvPlayer(sock=str(tmp_path / "none.sock"))
    assert p.status() is None


def _launch_argv(tmp_path, monkeypatch, **cfg):
    """Capture the argv ensure() would spawn (IPC never answers)."""
    launched = {}

    class P:
        def __init__(self, argv):
            launched["argv"] = argv

        def poll(self):
            return 0

    # ensure() waits ~5s for the socket; shorten by making _ipc fail fast —
    # it already does: connect() raises FileNotFoundError immediately, so
    # the retry loop is 50 x 0.1s. Patch time.sleep to skip the wait.
    monkeypatch.setattr("time.sleep", lambda *_: None)
    monkeypatch.setattr("subprocess.Popen", P)
    p = MpvPlayer(sock=str(tmp_path / "s.sock"), cfg=cfg)
    assert p.ensure() is False
    return launched["argv"]


def test_window_modes(tmp_path, monkeypatch):
    argv = _launch_argv(tmp_path, monkeypatch, mode="fullscreen", screen="2")
    assert "--idle=yes" in argv
    assert "--fullscreen" in argv and "--fs-screen=2" in argv
    assert argv[-1].startswith("--")  # no URL — instance starts idle

    argv = _launch_argv(tmp_path, monkeypatch, mode="maximized", screen="1")
    assert "--window-maximized" in argv and "--screen=1" in argv
    assert "--fullscreen" not in argv

    argv = _launch_argv(tmp_path, monkeypatch, mode="windowed", screen="2",
                        window_scale=2.0, window_geometry="+100+200")
    assert "--screen=2" in argv
    assert "--window-scale=2.0" in argv
    assert "--geometry=+100+200" in argv

    argv = _launch_argv(tmp_path, monkeypatch, mode="windowed", screen="2")
    assert "--geometry" not in " ".join(argv)


def test_window_screen_by_name(tmp_path, monkeypatch):
    """Output names route to --fs-screen-name/--screen-name; indices and
    keywords keep --fs-screen/--screen."""
    argv = _launch_argv(tmp_path, monkeypatch, mode="fullscreen",
                        screen="HDMI-1")
    assert "--fs-screen-name=HDMI-1" in argv
    assert not any(a.startswith("--fs-screen=") for a in argv)

    argv = _launch_argv(tmp_path, monkeypatch, mode="maximized",
                        screen="DP-3")
    assert "--screen-name=DP-3" in argv

    argv = _launch_argv(tmp_path, monkeypatch, mode="fullscreen",
                        screen="current")
    assert "--fs-screen=current" in argv


def test_play_reuses_live_instance(tmp_path, monkeypatch):
    """When the IPC socket answers, play() must NOT spawn a new mpv —
    it just sends loadfile with the start option."""
    sock = str(tmp_path / "t.sock")
    # mpv-version probe x2 (play->ensure), loadfile
    received = _fake_ipc_server(
        sock, [{"error": "success"}] * 3)
    spawned = []

    class P:
        def __init__(self, argv):
            spawned.append(argv)

        def poll(self):
            return 0

    monkeypatch.setattr("subprocess.Popen", P)
    p = MpvPlayer(sock=sock)
    p.play("http://x/master.m3u8", start=30)
    __import__("time").sleep(0.2)
    assert spawned == [], "play() must not spawn a second mpv"
    cmds = [r["command"] for r in received]
    assert ["loadfile", "http://x/master.m3u8", "replace", -1,
            {"start": "+30"}] in cmds
    assert not any(c[0] == "seek" for c in cmds)


def test_stop_captures_window_state(tmp_path):
    sock = str(tmp_path / "t.sock")
    replies = [{"error": "success"},                  # running() probe
               {"error": "success", "data": 100},     # window-x
               {"error": "success", "data": 200},     # window-y
               {"error": "success", "data": 1.5},     # current-window-scale
               {"error": "success", "data": 2},       # screen
               {"error": "success"}]                  # stop
    _fake_ipc_server(sock, replies)
    saved = []
    p = MpvPlayer(sock=sock, cfg={"mode": "windowed"})
    p.on_quit = lambda: saved.append(dict(p.cfg))
    p.stop()
    __import__("time").sleep(0.3)
    assert saved, "on_quit not called"
    assert saved[0]["window_geometry"] == "+100+200"
    assert saved[0]["window_scale"] == 1.5
    assert saved[0]["screen"] == "2"
