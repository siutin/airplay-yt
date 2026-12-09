import plistlib

from airplay_yt import plistio


def test_binary_roundtrip():
    doc = {"uuid": "abc-123", "Content-Location": "mlhls://x/master.m3u8",
           "Start-Position-Seconds": 12.5}
    blob = plistio.to_bin(doc)
    assert plistio.loads(blob) == doc


def test_xml_roundtrip():
    doc = {"duration": 100.0, "rate": 1.0, "readyToPlay": 1}
    out = plistio.loads(plistio.to_xml(doc))
    assert out["duration"] == 100.0
    assert out["readyToPlay"] == 1


def test_loads_accepts_str():
    xml = plistlib.dumps({"a": 1}, fmt=plistlib.FMT_XML).decode()
    assert plistio.loads(xml) == {"a": 1}
