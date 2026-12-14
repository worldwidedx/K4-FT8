"""Local FT8 sender, DXCC/CQ zone and US grid lookups. No network or radio I/O."""

import datetime
import re


_CALL = re.compile(r"(?=.{3,24}$)(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]+(?:/[A-Z0-9]+)*")
_GRID = re.compile(r"[A-R]{2}[0-9]{2}(?:[A-X]{2})?")
_ALIAS = re.compile(r"(=?)([A-Z0-9/]+)((?:\([0-9]{1,2}\)|\[[0-9]{1,2}\]|"
                    r"\{[A-Z]{2}\}|<[-+.0-9]+/[-+.0-9]+>|~[-+.0-9]+~)*)")
_SUFFIX = re.compile(r"[0-9AMPQR]|QRP|FD|FF|LH|LT|LGT")
_US_FAMILY = frozenset(("K", "KL", "KH6", "KH0", "KH2", "KH8", "KP2", "KP4", "KG4"))


def _call(text):
    value = text.strip().upper()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1]
    return value if _CALL.fullmatch(value) and value != "RR73" else ""


def sender(message):
    """Fallback for rows without the decoder's explicit station field."""
    words = message.upper().split()
    if len(words) < 2:
        return ""
    first = words[0]
    if first in ("CQ", "QRZ"):
        if re.fullmatch(r"[A-Z]{1,4}|[0-9]{3}", words[1]):
            return _call(words[2]) if len(words) >= 3 else ""
    elif first not in ("DE", "<...>") and not first.startswith("CQ_") and not _call(first):
        return ""
    return _call(words[1])


def grid(message):
    words = message.upper().split()
    if len(words) >= 3 and words[-1] != "RR73" and _GRID.fullmatch(words[-1]):
        return words[-1]
    return ""


class GridStates:
    """WSJT-X grid.dat is a four-character square to one or more states."""

    def __init__(self):
        self.states = {}

    @classmethod
    def parse(cls, data, *, require_complete=True):
        if not data or len(data) > 100_000:
            raise ValueError("Invalid grid.dat size")
        text = data.decode("ascii").strip()
        if not text.endswith(">"):
            raise ValueError("Incomplete grid.dat")
        result = cls()
        for block in text[:-1].split(">"):
            letters, _, entries = block.strip().partition("<")
            if not re.fullmatch("[A-R]{2}", letters):
                raise ValueError("Invalid grid field")
            for value in entries.split(","):
                digits, _, states = value.strip().partition(":")
                key = letters + digits
                if not re.fullmatch("[0-9]{2}", digits) or not re.fullmatch("[A-Z]{2}(?:-[A-Z]{2})*", states):
                    raise ValueError("Invalid grid entry")
                if key in result.states:
                    raise ValueError("Duplicate grid square")
                if key == "FN35" and states == "NY-VY":  # Typo in the bundled WSJT-X data.
                    states = "NY-VT"
                result.states[key] = states.replace("-", "/")
        if require_complete and len(result.states) < 600:
            raise ValueError("Incomplete US grid map")
        return result

    def lookup(self, locator):
        locator = locator.strip().upper()
        if not _GRID.fullmatch(locator) or locator == "RR73":
            return ""
        return self.states.get(locator[:4], "")


class Countries:
    """AD1C CTY.DAT index. Exact exceptions override longest-prefix matches."""

    def __init__(self):
        self.version = ""
        self.prefixes = {}
        self.exact = {}
        self.entities = {}

    @classmethod
    def parse(cls, data, *, require_complete=True):
        if not data or len(data) > 2_000_000:
            raise ValueError("Invalid CTY.DAT size")
        text = data.decode("utf-8-sig").strip()
        if not text.endswith(";"):
            raise ValueError("Incomplete CTY.DAT")
        result = cls()
        for record in text[:-1].split(";"):
            name, cq, itu, continent, lat, lon, offset, primary, aliases = (
                part.strip() for part in record.strip().split(":", 8))
            if not (name and len(name) <= 80 and name.isprintable()
                    and re.fullmatch(r"\*?[A-Za-z0-9/]+", primary)
                    and continent in ("EU", "NA", "SA", "AS", "OC", "AF", "AN")
                    and 1 <= int(cq) <= 40 and 1 <= int(itu) <= 90
                    and -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180
                    and -14 <= float(offset) <= 14):
                raise ValueError("Invalid CTY.DAT entity")
            # The starred entries are WAE-only. They can share their
            # aliases with valid DXCC entries, e.g. Sicily and Italy.
            if primary.startswith("*"):
                continue
            entity = (name, primary, int(cq))
            result.entities[primary] = entity
            for token in aliases.split(","):
                token = token.strip()
                match = _ALIAS.fullmatch(token) if len(token) <= 96 else None
                if not match:
                    raise ValueError("Invalid CTY.DAT alias")
                exact, key, modifiers = match.groups()
                if exact and re.fullmatch(r"VER[0-9]{8}", key):
                    date = key[3:]
                    datetime.date(int(date[:4]), int(date[4:6]), int(date[6:]))
                    if result.version and result.version != date:
                        raise ValueError("Conflicting CTY.DAT versions")
                    result.version = date
                    continue
                if exact and key == "VERSION":
                    continue
                override = re.search(r"\(([0-9]+)\)", modifiers)
                value = entity
                if override:
                    zone = int(override.group(1))
                    if not 1 <= zone <= 40:
                        raise ValueError("Invalid CQ zone override")
                    value = (name, primary, zone)
                target = result.exact if exact else result.prefixes
                target[key] = value
        if not result.prefixes:
            raise ValueError("No CTY.DAT prefixes")
        # A truncated HTTP transfer may end on a syntactically complete
        # country boundary. The daily Big CTY file includes both a version
        # marker and thousands of overrides. Require representative entries
        # at both ends of the alphabet before accepting a new download.
        if require_complete and (not result.version or len(result.entities) < 330
                                 or len(result.prefixes) < 3000 or len(result.exact) < 10000
                                 or not {"1A", "K", "VE", "DL", "ZS8"} <= result.entities.keys()):
            raise ValueError("Incomplete Big CTY database")
        return result

    def _resolve(self, value):
        while value:
            if value.endswith(("/MM", "/AM")):
                return None
            if value in self.exact:
                return self.exact[value]
            base, slash, suffix = value.rpartition("/")
            if not slash or not _SUFFIX.fullmatch(suffix):
                break
            value = base

        # A foreign operating prefix may precede or follow the home call.
        if "/" in value:
            left, right = value.split("/", 1)
            if len(left) == len(right) and left not in self.prefixes and right in self.prefixes:
                value = right
            else:
                value = left if len(left) <= len(right) else right
        for length in range(len(value), 0, -1):
            prefix = value[:length]
            entity = self.prefixes.get(prefix)
            if entity:
                # Guantanamo Bay has KG4 plus two letters. Other KG4
                # calls default to the USA unless explicitly listed.
                if prefix == "KG4" and len(value) not in (3, 5):
                    return self.entities.get("K")
                return entity
        return None

    def lookup(self, call):
        found = self._resolve(_call(call))
        if not found:
            return {}
        name, prefix, zone = found
        return dict(country=name, prefix=prefix, zone=zone)


_SHORT = {
    "K": "USA", "DL": "Germany", "HL": "S. Korea", "UA": "EU Russia",
    "UA9": "AS Russia", "ZL": "New Zealand", "9M2": "W. Malaysia",
    "9M6": "E. Malaysia", "EA8": "Canary Is.", "EA6": "Balearic Is.",
    "GI": "N. Ireland", "KP4": "Puerto Rico", "KG4": "Guantanamo",
}


def describe(call, countries, state="", *, include_zone=False, compact=False):
    """Short RX text. Only US-family DXCC entities get a state label."""
    hit = countries.lookup(call) if countries else {}
    if not hit:
        return ""
    prefix = hit["prefix"]
    if state and prefix in _US_FAMILY:
        return state
    if compact:
        name = prefix
    else:
        name = _SHORT.get(prefix, hit["country"]).replace("Islands", "Is.").replace("Island", "Is.")
        if len(name) > 13:
            name = prefix
    zone = "CQ %02d" % hit["zone"]
    if not name:
        return zone
    return name + (" · %02d" % hit["zone"] if include_zone else "")
