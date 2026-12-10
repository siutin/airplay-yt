import plistlib

from airplay_yt import fcup

MASTER = """#EXTM3U
#EXT-X-MEDIA:URI="mlhls://h/itag/233/mediadata.m3u8",TYPE=AUDIO,GROUP-ID="233",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=1500000,RESOLUTION=854x480,AUDIO="233"
mlhls://h/itag/229/mediadata.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1280x720,AUDIO="233"
mlhls://h/itag/230/mediadata.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=1920x1080,AUDIO="233"
mlhls://h/itag/617/mediadata.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=20000000,RESOLUTION=3840x2160,AUDIO="233"
mlhls://h/itag/999/mediadata.m3u8
"""


def test_fcup_request_structure():
    body = fcup.build_fcup_request("mlhls://h/master.m3u8", 7, "sess-1")
    doc = plistlib.loads(body)
    assert doc["type"] == "unhandledURLRequest"
    req = doc["request"]
    assert req["FCUP_Response_RequestID"] == 7
    assert req["FCUP_Response_URL"] == "mlhls://h/master.m3u8"
    assert req["FCUP_Response_Headers"]["X-Playback-Session-Id"] == "sess-1"
    assert "AppleCoreMedia" in req["FCUP_Response_Headers"]["User-Agent"]


def test_http_event_request_is_valid_http():
    raw = fcup.http_event_request("u", 1, "s")
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"POST /event HTTP/1.1")
    assert b"X-Apple-Session-ID: s" in head
    assert b"Content-Length: %d" % len(body) in head
    assert plistlib.loads(body)["request"]["FCUP_Response_URL"] == "u"


def test_pick_variant_prefers_highest_in_limit():
    uri, audio = fcup.pick_variant(MASTER, max_height=1080)
    assert uri == "mlhls://h/itag/617/mediadata.m3u8"
    assert audio == "mlhls://h/itag/233/mediadata.m3u8"


def test_pick_variant_caps_resolution():
    uri, _ = fcup.pick_variant(MASTER, max_height=720)
    assert uri == "mlhls://h/itag/230/mediadata.m3u8"


def test_pick_variant_falls_back_when_all_too_big():
    uri, _ = fcup.pick_variant(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=7680x4320\nx.m3u8\n",
        max_height=1080)
    assert uri == "x.m3u8"


def test_local_master_with_audio():
    m = fcup.local_master(True)
    assert 'URI="audio.m3u8"' in m
    assert "video.m3u8" in m


def test_parse_attrs_quoted_comma():
    a = fcup._parse_attrs('URI="x,y",TYPE=AUDIO,DEFAULT=YES')
    assert a["URI"] == "x,y"
    assert a["DEFAULT"] == "YES"


def test_expand_condensed():
    text = (
        '#EXTM3U\n'
        '#YT-EXT-CONDENSED-URL:BASE-URI="https://cdn/x",'
        'PARAMS="govp,gosq",PREFIX="s/"\n'
        '#EXTINF:3.0,\n'
        's/slices%3D0-99/0\n'
        '#EXT-X-ENDLIST\n')
    out = fcup.expand_condensed(text)
    assert "https://cdn/x/govp/slices%3D0-99/gosq/0" in out
    assert "s/slices" not in out


def test_rewrite_master_keeps_only_chosen():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/au",DEFAULT=YES
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/au2"
#EXT-X-STREAM-INF:BANDWIDTH=100,AUDIO="a"
mlhls://h/v1
#EXT-X-STREAM-INF:BANDWIDTH=200,AUDIO="a"
mlhls://h/v2
"""
    out = fcup.rewrite_master(master, "mlhls://h/v2", "mlhls://h/au")
    assert "video.m3u8" in out and "BANDWIDTH=200" in out
    assert 'URI="audio.m3u8"' in out
    assert "v1" not in out and "au2" not in out


def test_pick_subtitles():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="mlhls://h/sen",DEFAULT=YES,AUTOSELECT=YES
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="한국어",LANGUAGE="ko",URI="mlhls://h/sko",AUTOSELECT=YES
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/au"
#EXT-X-STREAM-INF:BANDWIDTH=100,AUDIO="a",SUBTITLES="subs"
mlhls://h/v1
"""
    subs = fcup.pick_subtitles(master)
    assert [s["lang"] for s in subs] == ["en", "ko"]
    assert subs[0]["uri"] == "mlhls://h/sen"
    assert subs[0]["group"] == "subs"


def test_rewrite_master_with_subtitles():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="https://tt/sen.m3u8",DEFAULT=YES
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/au",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=100,AUDIO="a",SUBTITLES="subs"
mlhls://h/v1
"""
    out = fcup.rewrite_master(master, "mlhls://h/v1", "mlhls://h/au")
    assert 'URI="https://tt/sen.m3u8"' in out  # https URI kept as-is
    assert 'URI="audio.m3u8"' in out
    assert 'SUBTITLES="subs"' in out


def test_preferred_subtitle_fallback():
    subs = [
        {"lang": "zh-TW", "uri": "u1", "name": "中文（台灣）"},
        {"lang": "en", "uri": "u2", "name": "English"},
        {"lang": "ja", "uri": "u3", "name": "日本語"},
    ]
    assert fcup.preferred_subtitle(subs, ["cht", "chs", "eng"])["uri"] == "u1"


def test_preferred_subtitle_fallback_order():
    subs = [{"lang": "zh", "uri": "u1"}, {"lang": "en", "uri": "u2"}]
    # no traditional Chinese -> falls back to simplified (bare zh)
    assert fcup.preferred_subtitle(subs, ["cht", "chs", "eng"])["uri"] == "u1"
    # zh must not satisfy cht directly
    assert fcup.preferred_subtitle(subs, ["cht"]) is None


def test_preferred_subtitle_english_region():
    subs = [{"lang": "en-GB", "uri": "u1"}, {"lang": "fr", "uri": "u2"}]
    assert fcup.preferred_subtitle(subs, ["eng"])["uri"] == "u1"


def test_rewrite_master_sub_map_localizes_subs():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="https://tt/sen.m3u8",DEFAULT=YES
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="繁中",LANGUAGE="zh-TW",URI="https://tt/szh.m3u8",DEFAULT=NO
#EXT-X-STREAM-INF:BANDWIDTH=100,SUBTITLES="subs"
mlhls://h/v1
"""
    out = fcup.rewrite_master(master, "mlhls://h/v1", None,
                              sub_map={"https://tt/szh.m3u8": "subs-1.m3u8"})
    assert 'URI="subs-1.m3u8"' in out
    assert 'URI="https://tt/sen.m3u8"' in out  # unmapped stays https


def test_rewrite_master_marks_default_subtitle():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="繁中",LANGUAGE="zh-TW",URI="https://tt/szh.m3u8",DEFAULT=NO
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="English",LANGUAGE="en",URI="https://tt/sen.m3u8",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=100,SUBTITLES="s"
mlhls://h/v1
"""
    out = fcup.rewrite_master(master, "mlhls://h/v1", None,
                              default_sub="https://tt/szh.m3u8")
    zh, en = [l for l in out.splitlines()
              if l.startswith("#EXT-X-MEDIA")]
    assert 'DEFAULT="YES"' in zh and 'DEFAULT="NO"' in en


def test_pick_variant_prefers_default_audio():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/dub-en",LANGUAGE="en",NAME="English",DEFAULT=NO,AUTOSELECT=YES
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="mlhls://h/orig-ja",LANGUAGE="ja",NAME="日本語",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=100,AUDIO="a"
mlhls://h/v1
"""
    video, audio = fcup.pick_variant(master)
    assert audio == "mlhls://h/orig-ja"
