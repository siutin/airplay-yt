"""End-to-end session flow with a mocked player + fake reverse channel."""
import unittest.mock

from airplay_yt import fcup
from airplay_yt.server import Session


def _mk_session(player=None):
    s = Session.__new__(Session)
    s.reverse_sock = unittest.mock.Mock()
    s.reverse_sock.sendall = unittest.mock.Mock()
    s.fcup_id = 0
    s._fcup_pending = None
    s.hls_base = "http://127.0.0.1:0/"
    s.apple_session_id = "sess"
    s.uuid = None
    s.player = player or unittest.mock.Mock()
    return s


def _play(s, location="mlhls://h/master.m3u8", start=3.0):
    s.handle_play({"x-apple-session-id": "sess"},
                  __import__("plistlib").dumps({
                      "uuid": "u",
                      "Content-Location": location,
                      "Start-Position-Seconds": start}))


def test_play_sends_fcup_and_launches_mpv(tmp_path):
    """/play -> /event out -> /action master -> /event for variants ->
    /action media -> mpv launches."""
    master = b"""#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=640x360
itag/229/mediadata.m3u8
"""
    media = b"#EXTM3U\n#EXTINF:1,\nhttps://cdn/x.ts\n"
    s = _mk_session()
    _play(s)
    # request 1: master playlist on the reverse channel
    assert s.reverse_sock.sendall.call_count == 1
    s.fcup_deliver(1, "mlhls://h/master.m3u8", master)
    # request 2: the chosen variant
    assert s.reverse_sock.sendall.call_count == 2
    s.fcup_deliver(2, "mlhls://h/itag/229/mediadata.m3u8", media)
    played = s.player.play.call_args[0][0]
    assert played.endswith("master.m3u8")
    assert s.player.play.call_args[0][1] == 3.0


def test_play_direct_location_no_fcup():
    s = _mk_session()
    _play(s, location="https://cdn/v.m3u8", start=0.0)
    s.reverse_sock.sendall.assert_not_called()
    s.player.play.assert_called_with("https://cdn/v.m3u8", 0.0)


def test_play_fetches_subtitle_renditions(tmp_path, monkeypatch):
    """Master with SUBTITLES renditions -> each is FCUP-fetched, expanded,
    dumped, and kept in the rewritten master."""
    master = b"""#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="subs/en.m3u8",DEFAULT=YES
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="au/a.m3u8",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=640x360,AUDIO="a",SUBTITLES="subs"
itag/229/mediadata.m3u8
"""
    media = b"#EXTM3U\n#EXTINF:1,\nhttps://cdn/x.ts\n"
    submedia = b"WEBVTT\n\n00:00.000 --> 00:02.000\nhello\n"
    dumped = {}
    monkeypatch.setattr("airplay_yt.server._dump",
                        lambda name, text: dumped.__setitem__(name, text))
    s = _mk_session()
    _play(s)
    s.fcup_deliver(1, "mlhls://h/master.m3u8", master)
    # requests: video + audio + 1 subtitle = 3 more
    assert s.reverse_sock.sendall.call_count == 4
    s.fcup_deliver(2, "mlhls://h/itag/229/mediadata.m3u8", media)
    s.fcup_deliver(3, "mlhls://h/au/a.m3u8", media)
    assert not dumped.get("master.m3u8")  # still waiting on subs
    s.fcup_deliver(4, "mlhls://h/subs/en.m3u8", submedia)
    assert dumped["subs-en.m3u8"].startswith("WEBVTT")
    assert 'URI="subs-en.m3u8"' in dumped["master.m3u8"]
    s.player.play.assert_called_once()
