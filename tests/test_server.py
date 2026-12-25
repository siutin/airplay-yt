import http.client
import plistlib
import threading
import unittest.mock

import airplay_yt.server as srv
from airplay_yt.server import Handler, Session


def _server(session):
    import http.server
    Handler.session = session
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd


def _conn(httpd):
    return http.client.HTTPConnection("127.0.0.1", httpd.server_port)


def test_play_direct_url_dispatches_to_mpv():
    session = unittest.mock.Mock(spec=Session)
    session.player = unittest.mock.Mock()
    session.handle_play = unittest.mock.Mock()
    httpd = _server(session)
    body = plistlib.dumps({
        "uuid": "u1", "Content-Location": "https://x/v.m3u8",
        "Start-Position-Seconds": 5.0}, fmt=plistlib.FMT_BINARY)
    c = _conn(httpd)
    c.request("POST", "/play", body=body, headers={
        "X-Apple-Session-ID": "s1",
        "Content-Type": "application/x-apple-binary-plist"})
    r = c.getresponse()
    assert r.status == 200
    session.handle_play.assert_called_once()
    httpd.shutdown()


def test_rate_and_scrub_forward_to_player():
    session = unittest.mock.Mock(spec=Session)
    session.player = unittest.mock.Mock()
    httpd = _server(session)
    c = _conn(httpd)
    c.request("POST", "/rate?value=0.0", body=b"")
    r = c.getresponse()
    assert r.status == 200
    r.read()
    session.player.pause.assert_called_with(True)
    c.request("POST", "/scrub?position=123.5", body=b"")
    r = c.getresponse()
    assert r.status == 200
    r.read()
    session.player.seek.assert_called_with(123.5)
    c.request("POST", "/stop", body=b"")
    r = c.getresponse()
    assert r.status == 200
    r.read()
    session.player.stop.assert_called_once()
    httpd.shutdown()


def test_teardown_quits_player():
    """TEARDOWN ends the cast session: mpv is quit so its window closes."""
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    c = _conn(httpd)
    c.request("TEARDOWN", "rtsp://10.0.1.46/1")
    r = c.getresponse()
    assert r.status == 200
    r.read()
    __import__("time").sleep(0.2)  # teardown runs after the reply flushes
    session.teardown.assert_called_once()
    httpd.shutdown()


def test_teardown_audio_stream_keeps_player():
    """A TEARDOWN naming only stream type 96 (audio) must not end the
    video — the phone tears down its audio RTP stream mid-session
    because we never consume it (UxPlay raop_handler_teardown)."""
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    c = _conn(httpd)
    body = plistlib.dumps({"streams": [{"type": 96, "streamID": 7}]})
    c.request("TEARDOWN", "rtsp://10.0.1.46/1", body=body)
    r = c.getresponse()
    assert r.status == 200
    r.read()
    __import__("time").sleep(0.2)
    session.teardown.assert_not_called()
    httpd.shutdown()


def test_playback_info_plist_shape():
    session = unittest.mock.Mock(spec=Session)
    session.playback_info_xml = unittest.mock.Mock(
        return_value=plistlib.dumps(
            {"duration": 10.0, "position": 1.0, "rate": 1.0},
            fmt=plistlib.FMT_XML))
    httpd = _server(session)
    c = _conn(httpd)
    c.request("GET", "/playback-info")
    r = c.getresponse()
    assert r.status == 200
    doc = plistlib.loads(r.read())
    assert doc["duration"] == 10.0
    httpd.shutdown()


def test_reverse_upgrades_and_stashes_socket():
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    raw = __import__("socket").create_connection(
        ("127.0.0.1", httpd.server_port))
    raw.sendall(b"POST /reverse HTTP/1.1\r\nUpgrade: PTTH/1.0\r\n"
                b"X-Apple-Purpose: event\r\nContent-Length: 0\r\n\r\n")
    resp = raw.recv(4096)
    assert b"101" in resp
    __import__("time").sleep(0.3)  # handler thread stashes socket after 101
    session.set_reverse.assert_called_once()
    raw.close()
    httpd.shutdown()


def test_rtsp_version_accepted_and_echoed():
    """iOS sends RTSP/1.0 on this port; server must reply in kind."""
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    raw = __import__("socket").create_connection(
        ("127.0.0.1", httpd.server_port))
    raw.sendall(b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n"
                b"Content-Length: 0\r\n\r\n")
    resp = raw.recv(4096)
    assert resp.startswith(b"RTSP/1.0 200")
    assert b"CSeq: 1" in resp
    raw.close()
    httpd.shutdown()


def test_fpsetup_16byte_request_returns_142bytes():
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    # fp-setup v2 record: "FPLY" + ver(2,1) + type(1) + BE32 len(4)
    #                     + payload(02 00 <mode> bb)
    body = b"FPLY" + bytes([2, 1, 1, 0]) + (4).to_bytes(4, "big") + \
        bytes([0x02, 0x00, 0x00, 0xBB])
    raw = __import__("socket").create_connection(
        ("127.0.0.1", httpd.server_port))
    raw.sendall(b"POST /fp-setup RTSP/1.0\r\nContent-Length: 16\r\n"
                b"CSeq: 0\r\n\r\n" + body)
    __import__("time").sleep(0.3)
    resp = raw.recv(4096)
    assert b"200" in resp.split(b"\r\n", 1)[0]
    assert b"Content-Length: 142" in resp
    raw.close()
    httpd.shutdown()


def test_fpsetup_v3_canned_reply():
    """v3 requests get the canned 142-byte reply for mode req[14]."""
    from airplay_yt.fairplay import REPLY_MESSAGE
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    body = b"FPLY" + bytes([3, 1, 1, 0]) + (4).to_bytes(4, "big") + \
        bytes([0x02, 0x00, 0x01, 0xBB])  # mode=1
    raw = __import__("socket").create_connection(
        ("127.0.0.1", httpd.server_port))
    raw.sendall(b"POST /fp-setup RTSP/1.0\r\nContent-Length: 16\r\n"
                b"CSeq: 0\r\n\r\n" + body)
    __import__("time").sleep(0.3)
    resp = raw.recv(4096)
    assert b"200" in resp.split(b"\r\n", 1)[0]
    assert resp.split(b"\r\n\r\n", 1)[1] == REPLY_MESSAGE[1]
    raw.close()
    httpd.shutdown()


def test_fpsetup_bad_length_rejected():
    session = unittest.mock.Mock(spec=Session)
    httpd = _server(session)
    c = _conn(httpd)
    c.request("POST", "/fp-setup", body=b"\x00" * 20)
    r = c.getresponse()
    assert r.status == 400
    httpd.shutdown()


def test_playback_info_empty_when_idle():
    """UxPlay returns a bare 200 with no body when nothing is playing."""
    session = Session.__new__(Session)
    session.player = unittest.mock.Mock()
    session.player.status.return_value = None
    assert session.playback_info_xml() == b""


def test_playback_info_eof_disconnects():
    """At item end UxPlay answers the poll by closing the connection —
    the client's cue to advance its queue — and resets the player.
    It keeps disconnecting (duration=-1) until the next /play."""
    session = Session.__new__(Session)
    session.player = unittest.mock.Mock()
    session.player.status.return_value = {
        "position": 10.0, "duration": 10.0, "paused": False, "eof": True}
    assert session.playback_info_xml() is None
    assert session._ended is True
    assert session._ended_signal is True
    session.player.stop.assert_called_once()
    # UxPlay reports duration=-1 until the next /play: every poll
    # disconnects, even if the player would answer something now.
    session.player.status.return_value = {
        "position": 0.0, "duration": 0.0, "paused": False, "eof": False}
    assert session.playback_info_xml() is None
    session.player.status.return_value = None
    assert session.playback_info_xml() is None


def test_playback_info_ignores_stale_eof_during_fetch():
    """A /play for the next item starts an FCUP fetch; while it runs mpv
    still reports the OLD file's stats. Answering pos=dur makes the phone
    read the new item as already-ended and drop the session (seen live
    2026-12-25: phone stopped polling ~1s after /play while mpv played
    on) — answer "not available" until the new file is loaded."""
    session = Session.__new__(Session)
    session.player = unittest.mock.Mock()
    session._fcup_pending = {"requests": {}, "want": {}, "got": {}}
    assert session.playback_info_xml() == b""
    session.player.status.assert_not_called()
    assert session._ended is False


def test_playback_info_ignores_stale_stats_for_new_item():
    """After a /play, eof/pos-at-end readings are the PREVIOUS item's
    stale stats — mpv serves the same localhost master.m3u8 URL for
    every item so `path` can't tell files apart. Suppress them until one
    healthy reading confirms the new file is loaded (seen live: phone
    dropped the session ~1s after /play while mpv played on)."""
    session = Session.__new__(Session)
    session.player = unittest.mock.Mock()
    session._playing_url = "http://127.0.0.1:9999/master.m3u8"
    session._item_new = True
    session.player.status.return_value = {
        "path": "http://127.0.0.1:9999/master.m3u8",   # same url, old file
        "position": 167.65, "duration": 167.63,
        "paused": False, "eof": True}
    assert session.playback_info_xml() == b""   # stale eof — "not available"
    assert session._ended is False
    assert session._item_new is True            # still unconfirmed
    # mpv still opening the file: no pos/dur yet — that's "not available"
    # too; a real XML claiming duration=0 makes the phone retry the item
    session.player.status.return_value = {
        "path": "http://127.0.0.1:9999/master.m3u8",
        "position": None, "duration": None,
        "paused": False, "eof": False}
    assert session.playback_info_xml() == b""
    assert session._item_new is True
    # first healthy reading proves the new file is loaded — normal
    # reporting (and EOF detection) resumes from here
    session.player.status.return_value = {
        "path": "http://127.0.0.1:9999/master.m3u8",
        "position": 1.0, "duration": 252.5, "paused": False, "eof": False}
    xml = session.playback_info_xml()
    assert b"<real>252.5</real>" in xml
    assert session._item_new is False
    assert session._ended is False


def test_playback_info_ignores_stale_path_after_fetch():
    """mpv still holds the previous item's file — same stale-status risk,
    caught by path mismatch."""
    session = Session.__new__(Session)
    session.player = unittest.mock.Mock()
    session._playing_url = "http://127.0.0.1:9999/master.m3u8"
    session.player.status.return_value = {
        "path": "http://127.0.0.1:9998/master.m3u8",
        "position": 167.65, "duration": 167.63,
        "paused": False, "eof": True}
    assert session.playback_info_xml() == b""
    assert session._ended is False


def test_playback_info_adopts_path_when_reattached():
    """Service restarted mid-cast: mpv is playing a file this Session
    never loadfile'd. Adopt whatever path mpv reports so EOF detection
    still works for the reattached session."""
    session = Session.__new__(Session)
    session.player = unittest.mock.Mock()
    session.player.status.return_value = {
        "path": "http://127.0.0.1:9999/master.m3u8",
        "position": 10.0, "duration": 10.0, "paused": False, "eof": True}
    assert session.playback_info_xml() is None   # eof → disconnect
    assert session._ended is True
    assert session._playing_url == "http://127.0.0.1:9999/master.m3u8"


def test_play_clears_ended_state():
    """A new /play re-arms playback-info after an item ended."""
    session = Session.__new__(Session)
    session._ended = True
    session.player = unittest.mock.Mock()
    body = plistlib.dumps({"uuid": "u1",
                           "Content-Location": "https://x/v.m3u8"},
                          fmt=plistlib.FMT_BINARY)
    session.handle_play({"x-apple-session-id": "s1"}, body)
    assert session._ended is False
    assert session._item_new is True
    assert session._playing_url == "https://x/v.m3u8"


def test_strip_range_param():
    assert srv._strip_range_param(
        "https://tt/x?v=1&range=0-600&fmt=vtt") == \
        "https://tt/x?v=1&fmt=vtt"
    assert srv._strip_range_param(
        "https://tt/x?v=1&range=0-600") == "https://tt/x?v=1"
    assert srv._strip_range_param("https://tt/x?v=1") == "https://tt/x?v=1"


def test_fetch_local_subs(tmp_path, monkeypatch):
    """Timedtext playlists are fetched server-side and rewritten as a
    single-segment local VOD playlist with the range param stripped —
    ranged timedtext requests return empty VTTs from YouTube."""
    playlist = ("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:DVR\n"
                "#EXT-X-TARGETDURATION:601\n"
                "#EXTINF:601.000,\n"
                "https://tt/seg.vtt?fmt=vtt&range=0-600\n")

    class _Resp:
        def read(self):
            return playlist.encode()

    monkeypatch.setattr(srv.urllib.request, "urlopen",
                        lambda *a, **k: _Resp())
    monkeypatch.setattr(srv, "HLS_DIR", str(tmp_path))
    m = srv._fetch_local_subs([{"lang": "en", "uri": "https://tt/pl.m3u8"}])
    assert m == {"https://tt/pl.m3u8": "subs-0.m3u8"}
    out = (tmp_path / "subs-0.m3u8").read_text()
    assert "https://tt/seg.vtt?fmt=vtt\n" in out
    assert "#EXT-X-PLAYLIST-TYPE:VOD" in out
    assert "#EXT-X-ENDLIST" in out


def test_fetch_local_subs_failure_is_skipped(monkeypatch):
    monkeypatch.setattr(srv.urllib.request, "urlopen",
                        unittest.mock.Mock(side_effect=OSError("boom")))
    assert srv._fetch_local_subs(
        [{"lang": "en", "uri": "https://tt/pl.m3u8"}]) == {}
