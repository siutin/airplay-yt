"""Minimal AirPlay-video receiver: accepts /play from an iOS client and plays
the handed-off media in mpv, with transport control (rate/scrub/playback-info)
bridged to mpv's JSON IPC.

Protocol cribbed from UxPlay (lib/http_handlers.h, lib/fcup_request.h).
"""
import http.server
import logging
import os
import plistlib
import re
import socket
import threading
import time
import urllib.parse
import urllib.request

from . import discovery, fcup
from .fairplay import FairPlay
from .pairing import Pairing, PairingSession
from .player import MpvPlayer

log = logging.getLogger("airplay-yt")

HLS_DIR = "/tmp/airplay-yt-hls"


class Session:
    """One AirPlay session: the reverse channel + playback state."""

    # class-level defaults so tests constructing via __new__ still work
    sub_langs = ()         # preferred subtitle languages, in order
    reverse_sock = None    # socket for POST /event (PTTH)
    _fcup_pending = None   # active mlhls fetch state
    _timing_running = False
    _ended = False         # current queue item finished (until next /play)
    _ended_signal = False  # True once, on the ended transition itself
    _playing_url = None    # url mpv should have loaded for the current item
    _item_new = False      # current item not yet confirmed playing in mpv
    _refresh_urls = []
    _refresh_ids = {}
    _refresh_stop = None
    _rev_lock = threading.Lock()

    def __init__(self, player_cfg=None, on_player_quit=None,
                 sub_langs=(), service_port=0):
        self.player = MpvPlayer(cfg=player_cfg)
        self.player.on_quit = on_player_quit
        self.sub_langs = tuple(sub_langs)
        self.service_port = service_port  # AirPlay TCP port; NTP UDP source
        self.pairing = Pairing()          # device Ed25519 identity
        self.reverse_sock = None          # socket for POST /event (PTTH)
        self.apple_session_id = None
        self.uuid = None
        self.fcup_id = 0
        self._fcup_pending = None         # active mlhls fetch state
        self._refresh_urls = []           # mlhls urls re-requested while playing
        self._refresh_ids = {}            # request_id -> url, deliveries to drain
        self._refresh_stop = threading.Event()
        self._rev_lock = threading.Lock()
        self.udp_socks = []               # keep-alive sockets for reported ports
        os.makedirs(HLS_DIR, exist_ok=True)
        # ffmpeg refuses https:// segments inside a file:// playlist
        # (protocol whitelist), so playlists are served over localhost HTTP
        self.hls_base = _serve_hls_dir(HLS_DIR)

    def bind_udp(self):
        """Bind a UDP socket, keep it open, return the socket."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("0.0.0.0", 0))
        self.udp_socks.append(s)
        return s

    def bind_udp_port(self):
        return self.bind_udp().getsockname()[1]

    def bind_timing_udp(self):
        """Timing socket for the RAOP NTP exchange. UxPlay binds this to the
        service port itself (UDP port == TCP port); iOS answers NTP requests
        from UxPlay instantly but ignored ours when they came from a random
        port — likely a sender-port sanity check on the client. Reuse the
        socket across SETUPs; fall back to a random port if taken."""
        for s in self.udp_socks:
            if s.getsockname()[1] == self.service_port:
                return s
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("0.0.0.0", self.service_port))
        except OSError:
            s.bind(("0.0.0.0", 0))
        self.udp_socks.append(s)
        return s

    # -- AirPlay NTP timing ----------------------------------------------
    def start_timing(self, sock, client_ip, client_port):
        """Poll the client's timingPort every ~3s (UxPlay raop_ntp.c):
        32B request 0x80 d2 00 07 | t3_echo(8B@8) | t1_send(8B@24)."""
        if getattr(self, "_timing_running", False):
            return
        self._timing_running = True

        def _q32_32():
            n = time.time_ns()
            secs = n // 1_000_000_000 + 2208988800  # NTP epoch (1900)
            return (secs << 32) | \
                int((n % 1_000_000_000) * (1 << 32) / 1_000_000_000)

        def loop():
            t3_echo = 0
            sock.settimeout(2)
            while self._timing_running:
                req = bytearray(32)
                req[0:4] = b"\x80\xd2\x00\x07"
                req[8:16] = t3_echo.to_bytes(8, "big")
                req[24:32] = _q32_32().to_bytes(8, "big")
                try:
                    sock.sendto(bytes(req), (client_ip, client_port))
                    resp, _ = sock.recvfrom(128)
                    if len(resp) >= 32:
                        t3_echo = int.from_bytes(resp[24:32], "big")
                except OSError as e:
                    log.debug("timing: %s", e)
                time.sleep(3)

        threading.Thread(target=loop, daemon=True).start()
        log.info("timing sync -> %s:%d", client_ip, client_port)

    # -- reverse channel ------------------------------------------------
    def set_reverse(self, sock):
        if self.reverse_sock:
            try:
                self.reverse_sock.close()
            except OSError:
                pass
        self.reverse_sock = sock
        # drain the channel: the phone writes PTTH responses / event data
        # here that we never consume — log it and keep the window open
        threading.Thread(target=self._drain_reverse, args=(sock,),
                         daemon=True).start()

    def _drain_reverse(self, sock):
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                log.info("reverse channel <- %dB: %r", len(data), data[:160])
        except OSError:
            pass
        log.info("reverse channel closed by phone")

    # -- FCUP playlist fetch state machine -------------------------------
    # POST /event goes out on the reverse channel; each POST /action on the
    # main channel delivers one playlist body and triggers the next request,
    # exactly like UxPlay's http_handler_action. /play never blocks.

    def _fcup_request(self, url):
        assert self.reverse_sock is not None, "no reverse channel"
        self.fcup_id += 1
        req = fcup.http_event_request(
            url, self.fcup_id, self.apple_session_id)
        with self._rev_lock:
            self.reverse_sock.sendall(req)
        self._fcup_pending["requests"][self.fcup_id] = url
        log.debug("fcup req id=%d %s", self.fcup_id, url)

    def _start_fcup_refresh(self, urls):
        """UxPlay keeps the reverse channel busy the whole session: its HLS
        pipeline re-fetches the media playlists every couple of seconds. We
        go silent after the initial fetch — and the phone closes the reverse
        channel ~3s later, killing the session. Mimic UxPlay: re-request the
        item's mlhls urls on a timer; the responses are drained, not used
        (our staged playlists are static VOD)."""
        if self._refresh_stop:
            self._refresh_stop.set()
        self._refresh_urls = list(urls)
        self._refresh_stop = threading.Event()
        stop = self._refresh_stop

        def loop():
            i = 0
            while not stop.wait(1.0):
                # an in-flight item fetch owns the channel — skip the tick
                if self._fcup_pending is not None:
                    continue
                sock = self.reverse_sock
                if sock is None or not self._refresh_urls:
                    continue
                url = self._refresh_urls[i % len(self._refresh_urls)]
                i += 1
                try:
                    self.fcup_id += 1
                    req = fcup.http_event_request(
                        url, self.fcup_id, self.apple_session_id)
                    with self._rev_lock:
                        sock.sendall(req)
                    self._refresh_ids[self.fcup_id] = url
                    log.debug("fcup refresh req id=%d %s", self.fcup_id, url)
                except OSError:
                    log.debug("fcup refresh: reverse channel gone")
                    return

        threading.Thread(target=loop, daemon=True).start()

    def fcup_deliver(self, request_id, url, data):
        """POST /action arrived with a playlist body -> drive next step."""
        if request_id in self._refresh_ids:
            url = self._refresh_ids.pop(request_id)
            log.debug("fcup refresh resp %s -> %dB", url, len(data))
            return
        p = self._fcup_pending
        if not p:
            log.info("fcup resp with no pending play (url=%s)", url)
            return
        url = url or p["requests"].pop(request_id, None)
        if not url:
            p["requests"].pop(request_id, None)
            log.info("fcup resp id=%s url unknown, %dB", request_id, len(data))
            return
        p["requests"].pop(request_id, None)
        log.info("fcup resp %s -> %dB", url, len(data))

        if url.endswith("/master.m3u8"):
            p["master"] = data.decode()
            video_rel, audio_rel = fcup.pick_variant(p["master"])
            log.info("variants: video=%s audio=%s", video_rel, audio_rel)
            base = url.rsplit("/", 1)[0] + "/"
            for kind, rel in (("video", video_rel), ("audio", audio_rel)):
                if not rel:
                    continue
                # urljoin won't resolve refs on unknown schemes like mlhls://
                full = rel if "://" in rel else base + rel
                p["want"][kind] = full
            # one outstanding event request at a time — back-to-back POSTs
            # on the reverse channel get dropped by the phone (seen live:
            # a video/audio pair lost the first request, stalling the item)
            if p["want"]:
                self._fcup_request(next(iter(p["want"].values())))
            # Subtitle renditions are real https:// URLs (timedtext
            # playlists) — mpv fetches them directly, no FCUP needed.
            for sub in fcup.pick_subtitles(p["master"]):
                log.info("subtitle rendition: %s %s",
                         sub["lang"], sub["name"])
            return

        # media playlist body
        kind = next((k for k, u in p["want"].items() if u == url), None)
        if kind is None:
            log.info("fcup resp for unexpected url %s", url)
            return
        p["got"][kind] = data
        outstanding = [u for k, u in p["want"].items() if k not in p["got"]]
        if outstanding:
            self._fcup_request(outstanding[0])
        else:
            self._fcup_finish()

    def _fcup_finish(self):
        p = self._fcup_pending
        video_text = fcup.expand_condensed(p["got"]["video"].decode())
        _dump("video.m3u8", video_text)
        if "audio" in p["want"]:
            _dump("audio.m3u8",
                  fcup.expand_condensed(p["got"]["audio"].decode()))
        subs = fcup.pick_subtitles(p["master"])
        pref = fcup.preferred_subtitle(subs, self.sub_langs)
        if pref:
            log.info("default subtitle: %s %s", pref["lang"], pref["name"])
        sub_map = _fetch_local_subs(subs) if subs else {}
        _dump("master.m3u8", fcup.rewrite_master(
            p["master"], p["want"]["video"], p["want"].get("audio"),
            default_sub=pref["uri"] if pref else None, sub_map=sub_map))
        total = sum(float(m.group(1)) for m in
                    re.finditer(r"#EXTINF:([\d.]+)", video_text))
        log.info("item duration: %.1fs uuid=%s", total, self.uuid)
        # set the expected path before clearing pending — a poll landing in
        # between must see "not available", not the old file's stale stats
        self._playing_url = f"{self.hls_base}master.m3u8"
        self._fcup_pending = None
        self.player.play(self._playing_url, p["start"])
        self._start_fcup_refresh([p["location"], *p["want"].values()])

    def teardown(self):
        """Cast session over — drop pending fetches and close mpv so its
        window disappears too (it respawns on the next cast)."""
        self._fcup_pending = None
        self._refresh_urls = []
        if self._refresh_stop:
            self._refresh_stop.set()
        self._ended = False
        self._playing_url = None
        self._timing_running = False   # stop the NTP polling thread
        self.player.quit()

    # -- /play ----------------------------------------------------------
    def handle_play(self, headers, body):
        self.apple_session_id = headers.get("x-apple-session-id")
        self._ended = False              # next queue item arrived
        self._item_new = True            # stale mpv stats until it loads
        doc = plistlib.loads(body)
        self.uuid = doc.get("uuid")
        location = doc.get("Content-Location", "")
        start = float(doc.get("Start-Position-Seconds", 0) or 0)
        self._refresh_urls = []          # stop refreshing the previous item
        proc = doc.get("clientProcName", "?")
        log.info("play: uuid=%s location=%s start=%s proc=%s",
                 self.uuid, location, start, proc)
        log.debug("play plist: %s", {k: (str(v)[:80]) for k, v in doc.items()})

        if location.startswith(("http://", "https://")):
            self._playing_url = location
            self.player.play(location, start)
            return

        # YouTube path: mlhls://<host>/<prefix>/master.m3u8 — kick off the
        # FCUP fetch; /action deliveries drive it to completion.
        self._fcup_pending = {
            "location": location, "start": start,
            "requests": {}, "want": {}, "got": {},
        }
        self._fcup_request(location)

    # -- transport ------------------------------------------------------
    def playback_info_xml(self):
        """XML body for GET /playback-info; None means the item finished —
        the handler then disconnects (UxPlay's cue for the phone to
        advance its queue)."""
        if self._ended:
            # UxPlay reports duration=-1 until the next /play — every poll
            # gets a disconnect, not just the first one.
            return None
        # While the next item is being fetched — or mpv hasn't finished
        # swapping the old file out — status still describes the PREVIOUS
        # item. Reporting its pos=dur makes the phone read a brand-new
        # item as already-ended and drop the session (seen live: phone
        # stopped polling ~1s after /play while mpv played on). Answer
        # "not available" like UxPlay does until the new file is loaded.
        if self._fcup_pending is not None:
            return b""
        st = self.player.status()
        if st is None:
            return b""    # like UxPlay: "playback_info not available"
        if self._playing_url is None:
            # reattached to an mpv we didn't start — adopt its file
            self._playing_url = st.get("path")
        elif st.get("path") != self._playing_url:
            return b""    # mpv still holds the previous item
        pos = st.get("position")
        dur = st.get("duration") or 0
        if self._item_new:
            # The current item just started — an eof/pos-at-end reading
            # can only be the previous file's stale stats, and empty
            # pos/dur readings mean mpv is still demuxing (mpv serves the
            # same localhost master.m3u8 URL for every item, so `path`
            # can't tell them apart). UxPlay reports "not available"
            # (position=-1) until its renderer is actually playing —
            # an XML claiming duration=0 or pos-at-end makes the phone
            # treat the item as broken, kill the session and retry it.
            if pos is None or dur <= 0 or st.get("eof") \
                    or pos >= dur - 0.05:
                return b""
            self._item_new = False
        if pos is None:
            return b""    # demux open / mid-seek — position unavailable
        if st.get("eof") or (dur > 0 and pos >= dur - 0.05):
            log.info("item ended (pos=%.2f dur=%.2f eof=%s) — "
                     "disconnecting playback-info", pos, dur, st.get("eof"))
            self._ended = True
            self._ended_signal = True   # handler drops all connections
            self.player.stop()
            if self.reverse_sock:
                try:
                    self.reverse_sock.close()
                except OSError:
                    pass
                self.reverse_sock = None
            return None   # ended → close the connection (UxPlay behaviour)
        log.debug("playback-info: pos=%.2f dur=%.2f paused=%s eof=%s",
                  pos, dur, st.get("paused"), st.get("eof"))
        info = {
            "duration": float(dur),
            "position": float(pos),
            "rate": 0.0 if st.get("paused") else 1.0,
            "readyToPlay": 1,
            "playbackBufferEmpty": 0,
            "playbackBufferFull": 1,
            "playbackLikelyToKeepUp": 1,
            "loadedTimeRanges": [
                {"start": float(pos), "duration": float(dur - pos)}],
            "seekableTimeRanges": [
                {"start": 0.0, "duration": float(dur)}],
        }
        return plistlib.dumps(info, fmt=plistlib.FMT_XML)


def _serve_hls_dir(directory):
    """Tiny localhost HTTP server exposing the generated playlists.

    Returns the base URL (http://127.0.0.1:<port>/)."""
    import functools
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    handler = functools.partial(SimpleHTTPRequestHandler, directory=directory)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}/"


def _dump(name, text):
    os.makedirs(HLS_DIR, exist_ok=True)
    with open(os.path.join(HLS_DIR, name), "w") as f:
        f.write(text)


def _strip_range_param(url):
    """Drop the `range` query param — YouTube's timedtext API returns an
    empty VTT for ranged requests; un-ranged it returns the full track."""
    url = re.sub(r"([?&])range=[^&]*&", r"\1", url)
    return re.sub(r"[?&]range=[^&]*$", "", url)


def _fetch_local_subs(renditions):
    """Fetch each timedtext playlist and rewrite it as a local
    single-segment VOD playlist pointing at the range-less (full-track)
    VTT URL. Returns {original_uri: local_playlist_name}."""
    sub_map = {}
    for i, r in enumerate(renditions):
        try:
            text = urllib.request.urlopen(r["uri"], timeout=5) \
                .read().decode()
            segs = [l.strip() for l in text.splitlines()
                    if l.strip() and not l.startswith("#")]
            if not segs:
                continue
            dur = sum(float(m.group(1)) for m in
                      re.finditer(r"#EXTINF:([\d.]+)", text)) or 600
            name = f"subs-{i}.m3u8"
            _dump(name, "\n".join([
                "#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD",
                f"#EXT-X-TARGETDURATION:{int(dur)}",
                f"#EXTINF:{dur:.3f},", _strip_range_param(segs[0]),
                "#EXT-X-ENDLIST", ""]))
            sub_map[r["uri"]] = name
        except Exception as e:
            log.warning("subtitle %s fetch failed: %s", r["lang"], e)
    return sub_map


def _read_http_response(sock):
    """Read one HTTP response (headers + Content-Length body) off a socket."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("reverse channel closed")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    clen = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            clen = int(line.split(b":", 1)[1].strip())
    while len(rest) < clen:
        chunk = sock.recv(65536)
        if not chunk:
            break
        rest += chunk
    return head + b"\r\n\r\n" + rest


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    session = None  # set by run()
    live = set()    # active connection handlers

    def setup(self):
        super().setup()
        type(self).live.add(self)

    def finish(self):
        type(self).live.discard(self)
        log.debug("connection from %s:%d closed",
                  self.client_address[0], self.client_address[1])
        super().finish()

    # -- helpers --------------------------------------------------------
    def send_response(self, code, message=None):
        """Match UxPlay's httpd wire format: a single
        "Server: AirTunes/220.68" header and no Date — the stdlib default
        stamps "Server: BaseHTTP/0.6 Python/…" plus a Date header."""
        self.log_request(code)
        self.send_response_only(code, message)
        self.send_header("Server", "AirTunes/220.68")

    def parse_request(self):
        """iOS uses RTSP/1.0 for the RAOP-style endpoints on this same port;
        normalize the version token so the stdlib parser accepts it."""
        raw = self.raw_requestline.decode("iso-8859-1").rstrip("\r\n")
        self._rtsp = bool(re.search(r"\sRTSP/\d\.\d$", raw))
        if self._rtsp:
            self.raw_requestline = (raw.rsplit(" ", 1)[0]
                                    + " HTTP/1.1\r\n").encode("iso-8859-1")
            self.protocol_version = "RTSP/1.0"
        else:
            self.protocol_version = "HTTP/1.1"
        return super().parse_request()

    def _ok(self, body=b"", ctype="text/x-apple-plist+xml"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    def _headers(self):
        return {k.lower(): v for k, v in self.headers.items()}

    def log_message(self, fmt, *a):
        log.info("%s %s", self.address_string(), fmt % a)

    def _close_other_connections(self):
        """UxPlay's raop_remove_hls_connections(): when an item ends every
        connection on the AirPlay channel is dropped — the client rebuilds
        the session before sending the next queue item. Without this the
        phone's leftover keep-alive connections seem to stall it."""
        for h in list(type(self).live):
            if h is self:
                continue
            h.close_connection = True
            try:
                h.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # -- dispatch -------------------------------------------------------
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/playback-info":
            xml = self.session.playback_info_xml()
            if xml is None:
                # item finished: UxPlay answers the next poll with a
                # disconnect — the cue for the client to advance its queue
                self.send_response(200)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                if getattr(self.session, "_ended_signal", None) is True:
                    self.session._ended_signal = False
                    self._close_other_connections()
                return
            # INFO-level so we can see exactly what the phone was told —
            # needed to diagnose the phone-side session drops
            if xml:
                info = plistlib.loads(xml)
                log.info("playback-info -> pos=%.2f dur=%.2f rate=%s",
                         info.get("position", -1), info.get("duration", -1),
                         info.get("rate"))
            else:
                log.info("playback-info -> empty (not available)")
            return self._ok(xml)
        if path == "/info":
            mac = discovery._device_id()
            fmt = plistlib.FMT_BINARY if \
                "binary" in (self.headers.get("Content-Type") or "") \
                or self.headers.get("X-Apple-ProtocolVersion") else \
                plistlib.FMT_XML
            return self._ok(plistlib.dumps({
                "deviceID": mac,
                "macAddress": mac,
                "pk": bytes.fromhex(
                    "736fddaa8d56c5f76df166fba2003a25cb040c4ba0c51"
                    "782bb0c20a1314794d3"),
                "features": 0x527FFEF7,
                "name": "AirPlay-YT",
                "pi": "2e388006-13ba-4041-9a67-25dd4a43d536",
                "vv": 2,
                "statusFlags": 68,
                "keepAliveLowPower": 1,
                "sourceVersion": "220.68",
                "keepAliveSendStatsAsBody": True,
                "model": "AppleTV3,2",
                "initialVolume": -15.0,
                "audioLatencies": [
                    # outputLatencyMicros is a BOOL false in UxPlay's /info
                    # (plist emitter quirk) — the only field-level diff vs
                    # our response, and plausibly what tells iOS this
                    # receiver doesn't want a separate RTP audio stream
                    # (UxPlay sessions never get SETUP streams=[96]).
                    {"type": 100, "inputLatencyMicros": 0,
                     "audioType": "default", "outputLatencyMicros": False},
                    {"type": 101, "inputLatencyMicros": 0,
                     "audioType": "default", "outputLatencyMicros": False},
                ],
                "audioFormats": [
                    {"audioOutputFormats": 67108860, "type": 100,
                     "audioInputFormats": 67108860},
                    {"audioOutputFormats": 67108860, "type": 101,
                     "audioInputFormats": 67108860},
                ],
                "displays": [{
                    "uuid": "e0ff8a27-6738-3d56-8a16-cc53aacee925",
                    "widthPhysical": 0, "heightPhysical": 0,
                    "width": 1920, "height": 1080,
                    "widthPixels": 1920, "heightPixels": 1080,
                    "rotation": False, "refreshRate": 1 / 60,
                    "maxFPS": 30, "overscanned": False, "features": 14,
                }],
            }, fmt=fmt), "application/x-apple-binary-plist")
        if path == "/server-info":
            # Legacy feature mask (0x27F) — a large features value here makes
            # iOS set up an encrypted FairPlay channel instead of plain
            # /reverse + /play (UxPlay ground truth: XML plist, features 639)
            return self._ok(plistlib.dumps({
                "features": 639,
                "macAddress": discovery._device_id(),
                "model": "AppleTV3,2",
                "osBuildVersion": "12B435",
                "protovers": "1.0",
                "srcvers": "220.68",
                "vv": 2,
                "deviceid": discovery._device_id(),
            }, fmt=plistlib.FMT_XML), "text/x-apple-plist+xml")
        log.info("GET %s -> stub", path)
        return self._ok()

    def do_PUT(self):
        body = self._body()
        log.info("PUT %s (%d bytes)", self.path, len(body))
        if "setProperty" in self.path:
            log.debug("setProperty body: %s", body[:300])
        return self._ok()

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        path = u.path
        q = urllib.parse.parse_qs(u.query)
        body = self._body()

        if path == "/reverse":
            return self._handle_reverse()
        if path == "/play":
            try:
                self.session.handle_play(self._headers(), body)
            except Exception:
                log.exception("play failed")
                self.send_response(500)
                self.end_headers()
                return
            return self._ok()
        if path == "/rate":
            val = float(q.get("value", ["0"])[0])
            self.session.player.pause(val == 0)
            return self._ok()
        if path == "/scrub":
            pos = q.get("position", [None])[0]
            if pos is None and body:
                pos = body.decode().split("=")[-1]
            if pos is not None:
                self.session.player.seek(float(pos))
            return self._ok()
        if path == "/stop":
            self.session.player.stop()
            return self._ok()
        if path == "/fp-setup":
            return self._handle_fpsetup(body)
        if path == "/pair-setup":
            return self._handle_pairsetup(body)
        if path == "/pair-verify":
            return self._handle_pairverify(body)
        if path == "/action":
            return self._handle_action(body)
        log.info("POST %s -> stub", path)
        return self._ok()

    def _handle_action(self, body):
        """Client pushes FCUP playlist responses here (unhandledURLResponse)."""
        try:
            doc = plistlib.loads(body)
        except Exception:
            log.warning("/action: unparseable body %dB", len(body))
            return self._ok()
        params = doc.get("params") or {}
        if doc.get("type") == "unhandledURLResponse":
            data = params.get("FCUP_Response_Data") or b""
            url = params.get("FCUP_Response_URL")
            rid = params.get("FCUP_Response_RequestID")
            status = params.get("FCUP_Response_StatusCode")
            log.info("/action FCUP resp id=%s url=%s status=%s %dB",
                     rid, url, status, len(data))
            self.session.fcup_deliver(rid, url, data)
        else:
            log.info("/action type=%s", doc.get("type"))
        return self._ok()

    def _octets(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _psession(self):
        if getattr(self, "_ps", None) is None:
            self._ps = PairingSession(self.session.pairing._p)
        return self._ps

    def _handle_pairsetup(self, body):
        if len(body) != 32:
            log.warning("pair-setup bad length %d", len(body))
            self.send_response(400)
            self.end_headers()
            return
        self._psession().mark_setup()
        self._octets(self.session.pairing.public_key())

    def _handle_pairverify(self, body):
        if len(body) < 4:
            self.send_response(400)
            self.end_headers()
            return
        ps = self._psession()
        if body[0] == 1:
            if len(body) != 4 + 32 + 32:
                self.send_response(400)
                self.end_headers()
                return
            try:
                ps.handshake(body[4:36], body[36:68])
                resp = ps.response()
            except ValueError as e:
                log.warning("pair-verify: %s", e)
                self.send_response(500)
                self.end_headers()
                return
            log.info("pair-verify stage 1 done")
            return self._octets(resp)
        if body[0] == 0:
            ok = len(body) == 68 and ps.finish(body[4:68])
            log.info("pair-verify stage 2: %s", "verified" if ok else "FAILED")
            if not ok:
                self.send_response(401)
                self.end_headers()
                return
            return self._octets(b"")
        self.send_response(400)
        self.end_headers()

    def _handle_fpsetup(self, body):
        """FairPlay selector-2 handshake: 16B request->142B, 164B->32B."""
        if getattr(self, "_fp", None) is None:
            self._fp = FairPlay()
        log.debug("fp-setup len=%d v=%#04x mode=%s", len(body),
                  body[4] if len(body) > 4 else -1,
                  body[14] if len(body) == 16 else body[12] if len(body) == 164 else "?")
        try:
            if len(body) == 16:
                resp = self._fp.setup(body)
            elif len(body) == 164:
                resp = self._fp.handshake(body)
            else:
                log.warning("fp-setup bad length %d", len(body))
                self.send_response(400)
                self.end_headers()
                return
        except ValueError as e:
            log.warning("fp-setup rejected: %s", e)
            self.send_response(501)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(resp)))
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.end_headers()
        self.wfile.write(resp)

    def _handle_reverse(self):
        """PTTH upgrade: reply 101 then keep the socket for POST /event."""
        self.send_response(101, "Switching Protocols")
        self.send_header("Connection", "Upgrade")
        self.send_header("Upgrade", "PTTH/1.0")
        self.end_headers()
        self.wfile.flush()
        # dup keeps the TCP connection alive for our use. Then close the
        # handler's fd directly — a plain close() just drops our reference
        # (no FIN, no shutdown), while the dup'd socket keeps the link up.
        # The handler loop must also stop or it races fcup reads.
        fd = os.dup(self.connection.fileno())
        self.session.set_reverse(socket.socket(fileno=fd))
        self.close_connection = True
        self.connection.close()
        log.info("reverse channel established")

    # -- RTSP stubs (RAOP-style methods iOS may send) ---------------------
    def do_OPTIONS(self):
        body = self._body()  # drain or leftover bytes parse as next request
        log.debug("%s %s body=%dB", self.command, self.path, len(body))
        self._rtsp_reply()

    def _rtsp_reply(self):
        self.send_response(200)
        self.send_header("Public", "SETUP, RECORD, FLUSH, TEARDOWN, "
                                   "OPTIONS, GET_PARAMETER, SET_PARAMETER")
        # UxPlay adds Audio-Jack-Status to every RTSP reply except RECORD
        if self.command != "RECORD":
            self.send_header("Audio-Jack-Status", "connected; type=digital")
        else:
            self.send_header("Audio-Latency", "11025")
            self.send_header("Audio-Jack-Status",
                             "connected; type=analog")
        if self.command == "TEARDOWN":
            self.send_header("Connection", "close")
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET_PARAMETER(self):
        body = self._body()
        ctype = self.headers.get("Content-Type", "")
        resp = b""
        if ctype == "text/parameters":
            for line in body.decode(errors="replace").split("\r\n"):
                if line == "volume":
                    resp += f"volume: {self.session.player.volume():.6f}\r\n".encode()
                elif line:
                    log.debug("GET_PARAMETER unknown: %r", line)
        self.send_response(200)
        self.send_header("Content-Type", "text/parameters")
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        if resp:
            self.wfile.write(resp)

    def do_SET_PARAMETER(self):
        body = self._body()
        if body.startswith(b"volume: "):
            try:
                self.session.player.set_volume(
                    float(body[8:].split(b"\r")[0]))
            except ValueError:
                pass
        else:
            log.debug("SET_PARAMETER %dB: %r", len(body), body[:80])
        self.send_response(200)
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_SETUP(self):
        """RAOP session setup: request bplist has ekey/eiv/timingPort (stage 1)
        and/or a streams array (stage 2). Response is a bplist with our ports."""
        body = self._body()
        try:
            req = plistlib.loads(body) if body else {}
        except Exception as e:
            log.warning("SETUP plist parse failed: %s", e)
            req = {}
        if req:
            log.info("SETUP keys=%s streams=%s",
                     sorted(req.keys()),
                     [s.get("type") for s in req.get("streams", [])])

        resp = {}
        if "ekey" in req or "eiv" in req or "timingPort" in req:
            tsock = self.session.bind_timing_udp()
            resp["timingPort"] = tsock.getsockname()[1]
            resp["eventPort"] = 0
            client_tport = req.get("timingPort", 0)
            if client_tport:
                self.session.start_timing(tsock, self.client_address[0],
                                          client_tport)
        if "streams" in req:
            resp["streams"] = [
                {"type": s.get("type", 0),
                 "dataPort": self.session.bind_udp_port(),
                 **({"controlPort": self.session.bind_udp_port()}
                    if s.get("type") == 96 else {})}
                for s in req["streams"]]

        out = plistlib.dumps(resp, fmt=plistlib.FMT_BINARY)
        self.send_response(200)
        self.send_header("Audio-Jack-Status", "connected; type=digital")
        self.send_header("Content-Type", "application/x-apple-binary-plist")
        cseq = self.headers.get("CSeq")
        if cseq:
            self.send_header("CSeq", cseq)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_TEARDOWN(self):
        body = self._body()
        log.debug("%s %s body=%dB %s", self.command, self.path,
                  len(body), body.hex()[:96])
        # UxPlay raop_handler_teardown: the body is a plist with a
        # "streams" array of {"type": 96|110} entries. Type 96 is the
        # audio RTP stream — the phone tears it down mid-session ~2s in
        # (we never consume its audio) — that must NOT stop the video.
        # Type 110 (mirroring) or a stream-less body ends the session.
        types = set()
        try:
            doc = plistlib.loads(body) if body else {}
            types = {s.get("type") for s in doc.get("streams", [])}
        except Exception as e:
            log.debug("teardown body unparsed: %s", e)
        self._rtsp_reply()
        self.close_connection = True  # UxPlay replies Connection: close
        if 96 in types:
            log.info("teardown streams=%s — audio stream only, "
                     "video continues", sorted(t for t in types if t))
            return
        self.session.teardown()

    do_ANNOUNCE = do_RECORD = do_FLUSH = do_OPTIONS


def run(port=7000, player_cfg=None, on_player_quit=None, sub_langs=()):
    session = Session(player_cfg=player_cfg, on_player_quit=on_player_quit,
                      sub_langs=sub_langs, service_port=port)
    Handler.session = session
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log.info("airplay-yt listening on :%d", port)
    httpd.serve_forever()
