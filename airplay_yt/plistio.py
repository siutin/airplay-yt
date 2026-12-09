"""Plist helpers — Apple's AirPlay messages are binary/XML plists."""
import plistlib


def loads(data):
    """Parse a binary or XML plist body into a python dict."""
    if isinstance(data, str):
        data = data.encode()
    return plistlib.loads(data)


def to_xml(obj):
    """Serialize a dict as an XML plist body."""
    return plistlib.dumps(obj, fmt=plistlib.FMT_XML)


def to_bin(obj):
    """Serialize a dict as a binary plist body."""
    return plistlib.dumps(obj, fmt=plistlib.FMT_BINARY)
