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


def test_play_keeps_https_subtitle_renditions(tmp_path, monkeypatch):
    """TYPE=SUBTITLES renditions carry real https:// timedtext URLs —
    they're kept as-is in the rewritten master (mpv fetches them
    directly), NOT FCUP-fetched."""
    master = b"""#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="https://tt/subs-en.m3u8",DEFAULT=YES
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/au/a.m3u8",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=640x360,AUDIO="a",SUBTITLES="subs"
mlhls://h/itag/229/mediadata.m3u8
"""
    media = b"#EXTM3U\n#EXTINF:1,\nhttps://cdn/x.ts\n"
    dumped = {}
    monkeypatch.setattr("airplay_yt.server._dump",
                        lambda name, text: dumped.__setitem__(name, text))
    s = _mk_session()
    _play(s)
    s.fcup_deliver(1, "mlhls://h/master.m3u8", master)
    # requests: master + video + audio only — subs are NOT FCUP-fetched
    assert s.reverse_sock.sendall.call_count == 3
    s.fcup_deliver(2, "mlhls://h/itag/229/mediadata.m3u8", media)
    s.fcup_deliver(3, "mlhls://h/au/a.m3u8", media)
    assert 'URI="https://tt/subs-en.m3u8"' in dumped["master.m3u8"]
    assert 'SUBTITLES="subs"' in dumped["master.m3u8"]
    s.player.play.assert_called_once()


def test_skip_short_item_reports_ended(tmp_path, monkeypatch):
    """An item whose playlist is below ads_seconds is never played —
    /playback-info reports it completed so the phone advances."""
    s = _mk_session()
    s.ads_seconds = 75
    _play(s)
    master = b"""#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=640x360
mlhls://h/itag/229/mediadata.m3u8
"""
    # 3 x 4s = 12s total -> ad-like
    media = b"#EXTM3U\n#EXTINF:4,\nhttps://cdn/a\n#EXTINF:4,\nhttps://cdn/b\n#EXTINF:4,\nhttps://cdn/c\n#EXT-X-ENDLIST\n"
    s.fcup_deliver(1, "mlhls://h/master.m3u8", master)
    s.fcup_deliver(2, "mlhls://h/itag/229/mediadata.m3u8", media)
    s.player.play.assert_not_called()
    import plistlib
    info = plistlib.loads(s.playback_info_xml())
    assert info["position"] == info["duration"] == 12.0
    assert info["rate"] == 1.0
