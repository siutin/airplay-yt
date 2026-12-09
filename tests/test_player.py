import json
import socket
import threading

from airplay_yt.player import MpvPlayer


def _fake_ipc_server(sock_path, replies):
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(sock_path)
    srv.listen(4)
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
    received = _fake_ipc_server(sock, [{"error": "success"}] * 3)
    p = MpvPlayer(sock=sock)
    p.running = lambda: True    # fake a live mpv so transport calls go through
    p.pause(True)
    p.seek(42.5)
    __import__("time").sleep(0.2)
    resp = p._ipc("get_property", "time-pos")
    assert resp == {"error": "success"}
    assert received[0]["command"] == ["set_property", "pause", True]
    assert received[1]["command"] == ["seek", 42.5, "absolute"]


def test_status_none_when_not_running(tmp_path):
    p = MpvPlayer(sock=str(tmp_path / "none.sock"))
    assert p.status() is None


def test_play_argv(tmp_path, monkeypatch):
    launched = {}

    class P:
        def __init__(self, argv):
            launched["argv"] = argv

        def poll(self):
            return 0

    monkeypatch.setattr("subprocess.Popen", P)
    p = MpvPlayer(fs_screen="2", sock=str(tmp_path / "s.sock"))
    p.play("http://x/master.m3u8", start=30)
    argv = launched["argv"]
    assert "--fullscreen" in argv
    assert "--fs-screen=2" in argv
    assert "--start=+30.0" in argv
    assert argv[-1] == "http://x/master.m3u8"


def _argv_for(tmp_path, monkeypatch, **cfg):
    launched = {}

    class P:
        def __init__(self, argv):
            launched["argv"] = argv

        def poll(self):
            return 0

    monkeypatch.setattr("subprocess.Popen", P)
    p = MpvPlayer(sock=str(tmp_path / "s.sock"), cfg=cfg)
    p.play("http://x/m.m3u8")
    return launched["argv"]


def test_window_modes(tmp_path, monkeypatch):
    argv = _argv_for(tmp_path, monkeypatch, mode="maximized", screen="1")
    assert "--window-maximized" in argv and "--screen=1" in argv
    assert "--fullscreen" not in argv

    argv = _argv_for(tmp_path, monkeypatch, mode="windowed", screen="2",
                     window_scale=2.0, window_geometry="+100+200")
    assert "--screen=2" in argv
    assert "--window-scale=2.0" in argv
    assert "--geometry=+100+200" in argv

    argv = _argv_for(tmp_path, monkeypatch, mode="windowed", screen="2")
    assert "--geometry" not in " ".join(argv)


def test_stop_captures_window_state(tmp_path):
    sock = str(tmp_path / "t.sock")
    replies = [{"error": "success", "data": 100},   # window-x
               {"error": "success", "data": 200},   # window-y
               {"error": "success", "data": 1.5},   # current-window-scale
               {"error": "success", "data": 2},     # screen
               {"error": "success"}]                # quit
    _fake_ipc_server(sock, replies)
    saved = []
    p = MpvPlayer(sock=sock, cfg={"mode": "windowed"})
    p.on_quit = lambda: saved.append(dict(p.cfg))
    p.running = lambda: True
    p.stop()
    __import__("time").sleep(0.3)
    assert saved, "on_quit not called"
    assert saved[0]["window_geometry"] == "+100+200"
    assert saved[0]["window_scale"] == 1.5
    assert saved[0]["screen"] == "2"
