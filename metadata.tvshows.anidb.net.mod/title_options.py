"""Pure AniDB title parsing and safe library item matching."""
import gzip
import io
import re
from urllib.parse import unquote
from xml.etree import ElementTree as ET

MAX_XML_BYTES = 64 * 1024 * 1024
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
TYPES = {"official": 0, "synonym": 1, "main": 2, "short": 3}
TITLES_URL = "https://raw.githubusercontent.com/Anime-Lists/anime-lists/master/animetitles.xml"


def title_options(data, aid):
    if len(data) > MAX_XML_BYTES:
        raise ValueError("Title list exceeds size limit")
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(MAX_XML_BYTES + 1)
        if len(data) > MAX_XML_BYTES:
            raise ValueError("Title list exceeds size limit")
    root = ET.fromstring(data)
    if root.tag == "anime":
        if root.get("id") != str(aid):
            return []
        elements = root.findall("titles/title")
    elif root.tag == "animetitles":
        anime = next((a for a in root.findall("anime") if a.get("aid") == str(aid)), None)
        elements = [] if anime is None else anime.findall("title")
    else:
        raise ValueError("Invalid AniDB XML")
    options = []
    seen = set()
    for title in elements:
        name = (title.text or "").strip()
        lang = title.get(XML_LANG, "").lower()
        kind = title.get("type", "other")
        if kind == "syn":
            kind = "synonym"
        if not name or (name, lang, kind) in seen:
            continue
        seen.add((name, lang, kind))
        options.append((name, lang, kind))
    # Preserve source order between titles with the same language and type.
    return sorted(options, key=lambda option: (option[1] != "en", option[1],
                                                TYPES.get(option[2], 4)))


def path_key(path):
    return unquote(path or "").rstrip("/")


def anidb_id(show):
    value = (show.get("uniqueid") or {}).get("anidb")
    if re.fullmatch(r"[0-9]+", str(value)):
        return str(value)
    return None


def find_show(shows, paths):
    keys = {path_key(path) for path in paths if path}
    matches = [show for show in shows if path_key(show.get("file")) in keys]
    return matches[0] if len(matches) == 1 else None
