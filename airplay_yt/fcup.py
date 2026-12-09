"""FCUP ("Fetch Content URL Playlist") — how an AirPlay receiver asks an iOS
client for HLS playlists over the /event reverse channel, and playlist
processing for YouTube's condensed-URL extension.

Reference: UxPlay lib/fcup_request.h.
"""
import plistlib
import re

_APPLE_TV_UA = (
    "AppleCoreMedia/1.0.0.11B554a (Apple TV; U; CPU OS 7_0_4 like Mac OS X; en_us"
)


def build_fcup_request(url, request_id, client_session_id):
    """XML plist body for `POST /event` on the reverse (PTTH) channel."""
    doc = {
        "sessionID": 1,
        "type": "unhandledURLRequest",
        "request": {
            "FCUP_Response_ClientInfo": 1,
            "FCUP_Response_ClientRef": 40030004,
            "FCUP_Response_RequestID": request_id,
            "FCUP_Response_URL": url,
            "sessionID": 1,
            "FCUP_Response_Headers": {
                "X-Playback-Session-Id": client_session_id,
                "User-Agent": _APPLE_TV_UA,
            },
        },
    }
    return plistlib.dumps(doc, fmt=plistlib.FMT_XML)


def http_event_request(url, request_id, client_session_id):
    """Full HTTP request bytes to send on the reverse socket."""
    body = build_fcup_request(url, request_id, client_session_id)
    headers = (
        "POST /event HTTP/1.1\r\n"
        f"X-Apple-Session-ID: {client_session_id}\r\n"
        "Content-Type: text/x-apple-plist+xml\r\n"
        f"Content-Length: {len(body)}\r\n"
        "\r\n"
    ).encode()
    return headers + body


def pick_variant(master_text, max_height=1080):
    """Choose a video variant URI (+ default audio URI) from a master m3u8.

    Returns (video_uri, audio_uri_or_None).
    """
    audio_groups = {}
    variants = []
    pending_attrs = None
    for line in master_text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = _parse_attrs(line.split(":", 1)[1])
            if attrs.get("TYPE") == "AUDIO":
                audio_groups.setdefault(
                    attrs.get("GROUP-ID"), []).append(attrs)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            pending_attrs = _parse_attrs(line.split(":", 1)[1])
        elif line and not line.startswith("#") and pending_attrs is not None:
            height = int(
                pending_attrs.get("RESOLUTION", "0x0").split("x")[1] or 0)
            variants.append(
                (height, int(pending_attrs.get("BANDWIDTH", 0)), line,
                 pending_attrs.get("AUDIO")))
            pending_attrs = None
    if not variants:
        return None, None
    eligible = [v for v in variants if v[0] <= max_height] or variants
    height, _bw, uri, audio_group = max(eligible, key=lambda v: v[1])

    def pick_audio(rends):
        # YouTube lists auto-dubbed tracks alongside the original; the
        # phone marks the intended one DEFAULT=YES — prefer it so we
        # don't grab e.g. an English dub by accident.
        for r in rends:
            if r.get("DEFAULT") == "YES":
                return r.get("URI")
        return rends[0].get("URI") if rends else None

    rends = audio_groups.get(audio_group, []) if audio_group else []
    audio_uri = pick_audio(rends)
    if audio_uri is None and audio_groups:
        audio_uri = pick_audio(next(iter(audio_groups.values())))
    return uri, audio_uri


def pick_subtitles(master_text):
    """All TYPE=SUBTITLES renditions from a master m3u8.

    Returns a list of dicts {group, name, lang, uri} — one per language.
    YouTube delivers captions as WEBVTT media playlists referenced from
    the master, fetched over FCUP like the audio rendition.
    """
    subs = []
    for line in master_text.splitlines():
        line = line.strip()
        if not line.startswith("#EXT-X-MEDIA:"):
            continue
        attrs = _parse_attrs(line.split(":", 1)[1])
        if attrs.get("TYPE") != "SUBTITLES":
            continue
        uri = attrs.get("URI")
        if not uri:
            continue
        subs.append({
            "group": attrs.get("GROUP-ID"),
            "name": attrs.get("NAME", ""),
            "lang": attrs.get("LANGUAGE", ""),
            "uri": uri,
        })
    return subs


# mpv-style pseudo language codes onto the BCP-47 tags YouTube emits:
# cht = Chinese traditional (zh-TW/zh-Hant...), chs = simplified (zh-CN,
# bare zh — YouTube's default "中文" is simplified).
_CHT = {"zh-tw", "zh-hk", "zh-mo", "zh-hant"}
_CHS = {"zh", "zh-cn", "zh-sg", "zh-my", "zh-hans"}

# ISO-639-2 (what mpv slang/configs use) -> ISO-639-1/BCP-47 prefix
_6392 = {"eng": "en", "zho": "zh", "chi": "zh", "jpn": "ja", "kor": "ko",
         "fra": "fr", "fre": "fr", "deu": "de", "ger": "de", "spa": "es",
         "por": "pt", "ita": "it", "vie": "vi", "tha": "th", "ind": "id",
         "msa": "ms", "may": "ms", "rus": "ru", "ara": "ar", "hin": "hi"}


def _lang_matches(lang, pref):
    lang, pref = lang.lower(), pref.lower()
    if pref == "cht":
        return lang in _CHT or lang.startswith("zh-hant")
    if pref == "chs":
        return lang in _CHS or lang.startswith("zh-hans")
    pref = _6392.get(pref, pref)
    return lang == pref or lang.startswith(pref + "-")


def preferred_subtitle(subs, prefs):
    """First rendition matching the preference chain (e.g. cht->chs->eng),
    or None when nothing matches."""
    for pref in prefs:
        for sub in subs:
            if _lang_matches(sub["lang"], pref):
                return sub
    return None


def _set_attr(line, key, value):
    # attribute values may be quoted (URI="...") or bare (DEFAULT=YES)
    pat = rf'({re.escape(key)}=)(?:"[^"]*"|[^,"]*)'
    if re.search(pat, line):
        return re.sub(pat, rf'\g<1>"{value}"', line, count=1)
    return f'{line},{key}="{value}"'


def _parse_attrs(text):
    attrs = {}
    key = ""
    val = ""
    in_key = True
    in_quote = False
    for ch in text + ",":
        if ch == '"':
            in_quote = not in_quote
            continue
        if in_key and ch == "=":
            in_key = False
        elif not in_key and ch == "," and not in_quote:
            attrs[key.strip()] = val.strip()
            key, val, in_key = "", "", True
        elif in_key:
            key += ch
        else:
            val += ch
    return attrs


def expand_condensed(text):
    """Expand a YouTube #YT-EXT-CONDENSED-URL media playlist to real URLs.

    Segment lines look like `s/<comp>/<comp>`; each component is prefixed
    by the matching PARAMS name and the PREFIX replaced by BASE-URI/ —
    UxPlay's adjust_yt_condensed_playlist.
    """
    meta = None
    for line in text.splitlines():
        if line.startswith("#YT-EXT-CONDENSED-URL:"):
            meta = _parse_attrs(line.split(":", 1)[1])
            break
        if line.startswith("#EXTINF"):
            break
    if not meta:
        return text
    base = meta.get("BASE-URI", "")
    params = meta.get("PARAMS", "").split(",")
    prefix = meta.get("PREFIX", "")
    if not base or not params or not prefix:
        return text
    out = []
    for line in text.split("\n"):
        if line.startswith(prefix):
            comps = line[len(prefix):].split("/")
            seg = base + "/" + "/".join(
                f"{p}/{c}" for p, c in zip(params, comps))
            rest = comps[len(params):]
            if rest:
                seg += "/" + "/".join(rest)
            out.append(seg)
        else:
            out.append(line)
    return "\n".join(out)


def rewrite_master(master_text, video_uri, audio_uri, default_sub=None):
    """Rewrite the delivered master playlist to point at our local expanded
    files, keeping all attributes (BANDWIDTH/CODECS/SUBTITLES) so ffmpeg
    associates the renditions with the video variant. TYPE=SUBTITLES
    renditions keep their original https:// URIs — timedtext playlists
    are fetchable directly. Other variants/renditions are dropped —
    their mlhls:// URIs are dead."""
    out = []
    lines = master_text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-STREAM-INF:"):
            # the variant URI is the next non-comment line
            j = i + 1
            while j < len(lines) and lines[j].startswith("#"):
                j += 1
            uri = lines[j].strip() if j < len(lines) else ""
            if uri == video_uri:
                out.append(line)
                out.append("video.m3u8")
            i = j + 1
            continue
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = _parse_attrs(line.split(":", 1)[1])
            if attrs.get("TYPE") == "SUBTITLES":
                if default_sub is not None:
                    # force exactly one DEFAULT=YES so mpv/ffmpeg picks
                    # the preferred language without --slang guessing
                    line = _set_attr(line, "DEFAULT",
                                     "YES" if attrs.get("URI") == default_sub
                                     else "NO")
                out.append(line)  # keep https:// timedtext URI as-is
            elif audio_uri and f'URI="{audio_uri}"' in line:
                out.append(line.replace(
                    f'URI="{audio_uri}"', 'URI="audio.m3u8"'))
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def total_duration(media_text):
    """Sum of #EXTINF durations in a media playlist (seconds)."""
    total = 0.0
    for line in media_text.splitlines():
        if line.startswith("#EXTINF:"):
            try:
                total += float(line.split(":", 1)[1].split(",")[0])
            except ValueError:
                pass
    return total


def local_master(audio_present):
    """Local master m3u8 referencing our expanded playlist files."""
    lines = ["#EXTM3U"]
    if audio_present:
        lines.append('#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",'
                     'URI="audio.m3u8",DEFAULT=YES')
        lines.append('#EXT-X-STREAM-INF:AUDIO="a"')
    else:
        lines.append("#EXT-X-STREAM-INF:")
    lines.append("video.m3u8")
    return "\n".join(lines) + "\n"
