"""End-to-end session flow with a mocked player + fake reverse channel."""
import unittest.mock

from airplay_yt import fcup
from airplay_yt.server import Session


def _mk_session(reverse_body=b"", player=None):
    s = Session.__new__(Session)
    s.reverse_sock = unittest.mock.Mock()
    s.reverse_sock.sendall = unittest.mock.Mock()
    s.fcup_id = 0
    s.apple_session_id = "sess"
    s.uuid = None
    s.player = player or unittest.mock.Mock()
    return s


def test_play_sends_fcup_and_launches_mpv(tmp_path):
    master = b"""#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=640x360
itag/229/mediadata.m3u8
"""
    media = b"#EXTM3U\n#EXTINF:1,\nhttps://cdn/x.ts\n"
    s = _mk_session()
    s._fetch = unittest.mock.Mock(side_effect=[master, media])
    s.handle_play({"x-apple-session-id": "sess"},
                  __import__("plistlib").dumps({
                      "uuid": "u",
                      "Content-Location": "mlhls://h/master.m3u8",
                      "Start-Position-Seconds": 3.0}))
    assert s._fetch.call_count == 2
    played = s.player.play.call_args[0][0]
    assert played.startswith("file://")
    assert s.player.play.call_args[0][1] == 3.0


def test_play_direct_location_no_fcup():
    s = _mk_session()
    s._fetch = unittest.mock.Mock()
    s.handle_play({"x-apple-session-id": "sess"},
                  __import__("plistlib").dumps({
                      "uuid": "u",
                      "Content-Location": "https://cdn/v.m3u8"}))
    s._fetch.assert_not_called()
    s.player.play.assert_called_with("https://cdn/v.m3u8", 0.0)
