"""mDNS advertisement via avahi-publish-service."""
import socket
import subprocess

SRCVERS = "220.68"
MODEL = "AppleTV3,2"
FEATURES = "0x527FFEF7"
PK = "736fddaa8d56c5f76df166fba2003a25cb040c4ba0c51782bb0c20a1314794d3"


def _device_id():
    import uuid
    mac = uuid.getnode()
    return ":".join(f"{(mac >> 8 * i) & 0xff:02x}" for i in range(5, -1, -1))


def _raop_name(name):
    """RAOP service name is '<HEXMAC>@<name>' (uppercase hex, no colons)."""
    return _device_id().replace(":", "").upper() + "@" + name


def advertise(name, port):
    """Advertise both _airplay._tcp (video channel) and _raop._tcp (audio
    channel) like a real AppleTV. Returns list of Popen handles."""
    airplay_txt = [
        f"deviceid={_device_id()}",
        f"features={FEATURES},0x0",
        f"model={MODEL}",
        f"srcvers={SRCVERS}",
        "pi=2e388006-13ba-4041-9a67-25dd4a43d536",
        f"pk={PK}",
        "vv=2",
        "flags=0x4",
        "pw=false",
    ]
    raop_txt = [
        "ch=2",                 # audio channels
        "cn=0,1,2,3",           # codecs: PCM, ALAC, AAC, AAC-ELD
        "da=true",
        "et=0,3,5",             # encryption: none, FairPlay, FairPlay SAPv2.5
        "vv=2",
        f"ft={FEATURES},0x0",
        f"am={MODEL}",
        "md=0,1,2",             # metadata: text, artwork, progress
        "rhd=5.6.0.0",
        "pw=false",
        "sf=0x4",
        "sr=44100",
        "ss=16",
        "sv=false",
        "tp=UDP",
        "txtvers=1",
        f"vs={SRCVERS}",
        "vn=65537",
        f"pk={PK}",
    ]
    return [
        subprocess.Popen(["avahi-publish-service", name, "_airplay._tcp",
                          str(port), *airplay_txt]),
        subprocess.Popen(["avahi-publish-service", _raop_name(name),
                          "_raop._tcp", str(port), *raop_txt]),
    ]
