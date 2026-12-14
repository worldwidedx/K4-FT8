"""Fetch only the callsign data maintained in the official WSJT-X project."""

import datetime
import io
import re
import time
import urllib.request


_SOURCE = "https://raw.githubusercontent.com/WSJTX/wsjtx/master/ALLCALL7.TXT"
_HEADER_SIZE = 512
_MONTHS = ("January February March April May June July August September October "
           "November December").split()
_DATE = re.compile(rb"^// Updated on ([A-Za-z]+) ([0-9]{1,2})(?:st|nd|rd|th)?, "
                   rb"([0-9]{4})\.?\r?$", re.MULTILINE)
_CALL = re.compile(rb"(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]+(?:/[A-Z0-9]+)?,")
_MAX_TEXT = 4_000_000


def allcall_version(data):
    """Get the release date from the WSJT-X file header, regardless of locale."""
    if not data.startswith(b"// Callsign database"):
        raise ValueError("Unexpected ALLCALL7 header")
    match = _DATE.search(data[:1024])
    if not match:
        raise ValueError("Missing ALLCALL7 release date")
    month, day, year = match.groups()
    updated = datetime.date(int(year), _MONTHS.index(month.decode("ascii")) + 1, int(day))
    return updated.strftime("%Y%m%d")


def parse_allcall(data):
    """Validate the entire text, including the declared count and end marker."""
    if len(data) > _MAX_TEXT:
        raise ValueError("ALLCALL7 too large")
    allcall_version(data)
    count = re.search(rb"^// Contains ([0-9]{1,6}) callsigns\b", data[:1024], re.MULTILINE)
    if not count or not 50_000 <= int(count[1]) <= 350_000:
        raise ValueError("Invalid ALLCALL7 count")
    calls = set()
    lines = io.BytesIO(data)
    for line in lines:
        line = line.rstrip(b"\r\n")
        if not calls and line.startswith(b"//"):
            continue
        if line == b"ZZZZ":
            if lines.read(1) or len(calls) != int(count[1]):
                raise ValueError("ALLCALL7 count or terminator mismatch")
            return frozenset(calls)
        if not 4 <= len(line) <= 16 or not _CALL.fullmatch(line):
            raise ValueError("Invalid ALLCALL7 entry")
        call = line[:-1].decode("ascii")
        if call in calls or len(calls) >= int(count[1]):
            raise ValueError("Duplicate or unexpected ALLCALL7 entry")
        calls.add(call)
    raise ValueError("Incomplete ALLCALL7 file")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected WSJT-X file redirect")


def _fetch(header_only):
    headers = {"User-Agent": "K4-FT8/1.0", "Accept-Encoding": "identity"}
    if header_only:
        headers["Range"] = "bytes=0-%d" % (_HEADER_SIZE - 1)
    request = urllib.request.Request(_SOURCE, headers=headers)
    deadline = time.monotonic() + 15
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(request, timeout=6) as response:
        if response.geturl() != _SOURCE:
            raise ValueError("Unexpected WSJT-X data source")
        if header_only:
            # Never silently download the whole list on startup.
            if response.status != 206 or not response.headers.get("Content-Range", "").startswith(
                    "bytes 0-%d/" % (_HEADER_SIZE - 1)):
                raise ValueError("WSJT-X header unavailable")
            return response.read(_HEADER_SIZE)
        length = response.headers.get("Content-Length")
        if response.status != 200 or (length and not 0 < int(length) <= _MAX_TEXT):
            raise ValueError("Invalid ALLCALL7 download")
        data = bytearray()
        while len(data) <= _MAX_TEXT:
            if time.monotonic() >= deadline:
                raise TimeoutError("ALLCALL7 download timed out")
            chunk = response.read1(min(65536, _MAX_TEXT + 1 - len(data)))
            if not chunk:
                if length and len(data) != int(length):
                    raise ValueError("Incomplete ALLCALL7 response")
                return bytes(data)
            data.extend(chunk)
    raise ValueError("Oversized ALLCALL7 response")


def latest_allcall():
    """Read just the WSJT-X update date, without uploading operator data."""
    version = allcall_version(_fetch(True))
    if version > datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d"):
        raise ValueError("Invalid WSJT-X callsign list date")
    return version


def download_allcall(version):
    """The caller validates every record before replacing the previous list."""
    data = _fetch(False)
    if allcall_version(data) != version:
        raise ValueError("The published version changed. Check again next time.")
    return data
