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
