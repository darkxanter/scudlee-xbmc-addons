"""Cached AniDB, Anime-Lists and legacy artwork API clients."""
import gzip
import io
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

MAX_BYTES = 64 * 1024 * 1024
API = "http://api.anidb.net:9001/httpapi?request=anime&client=xbmcscrap&clientver=1&protover=1&aid="
TVDB = "https://api.thetvdb.com/"
IMAGE = "https://artworks.thetvdb.com/banners/"
TMDB = "https://api.themoviedb.org/3/"
TMDB_KEY = "f090bb54758cabf231fb605d3e3e0468"
TVDB_KEY = "439DFEBA9D3059C6"


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


class Client:
    def __init__(self, profile, legacy_cache, settings, log=lambda message: None):
        self.profile = Path(profile)
        self.cache = self.profile / "cache"
        self.legacy_cache = Path(legacy_cache)
        self.settings = settings
        self.log = log
        self.token = None
        self.tvdb_auth_failed = False

    def fetch(self, url, key=None, max_age=86400, *, headers=None, body=None, validate=None):
        path = self.cache / key if key else None
        if path:
            for candidate in (path, self.legacy_cache / key):
                try:
                    if time.time() - candidate.stat().st_mtime < max_age:
                        data = candidate.read_bytes()
                        if validate:
                            validate(data)
                        return data
                except (OSError, ValueError, ET.ParseError):
                    pass
        req = Request(url, data=body, headers={"User-Agent": "Kodi AniDB scraper/3.0",
                     "Accept-Encoding": "gzip", **(headers or {})})
        with urlopen(req, timeout=25) as response:
            data = response.read(MAX_BYTES + 1)
        if data.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Metadata response too large")
        if validate:
            validate(data)
        if path:
            atomic_write(path, data)
        return data

    def xml(self, url, key):
        # URL-specific cache keys avoid mixing custom mapping sources.
        digest = hashlib.sha256(url.encode()).hexdigest()[:16]
        return ET.fromstring(self.fetch(url, digest + "-" + key, validate=ET.fromstring))

    def titles(self):
        return self.xml(self.settings["AnimeTitlesUrl"], "animetitles.xml")

    def anime(self, aid):
        if not re.fullmatch(r"[0-9]{1,12}", str(aid)):
            raise ValueError("Invalid AniDB ID")
        key = str(aid) + ".xml"
        def valid(data):
            root = ET.fromstring(data)
            if root.tag != "anime" or root.get("id") != str(aid):
                raise ValueError("AniDB error: " + (root.text or root.tag))
        # Serialize and rate-limit actual API requests across scraper invocations.
        self.cache.mkdir(parents=True, exist_ok=True)
        lock = self.cache / "anidb.lock"
        start = time.monotonic()
        while True:
            try:
                fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 120:
                        lock.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() - start > 90:
                    raise TimeoutError("AniDB cache lock")
                time.sleep(.25)
        try:
            for p in (self.cache / key, self.legacy_cache / key):
                try:
                    if time.time() - p.stat().st_mtime < 86400:
                        data = p.read_bytes()
                        valid(data)
                        return ET.fromstring(data)
                except (OSError, ValueError, ET.ParseError):
                    pass
            stamp = self.cache / "anidb-last-request"
            try:
                last = float(stamp.read_text())
            except (OSError, ValueError):
                last = 0
            delay = max(2.0, float(self.settings["DelayValue"]))
            time.sleep(max(0, min(delay, last + delay - time.time())))
            atomic_write(stamp, str(time.time()).encode())
            return ET.fromstring(self.fetch(API + str(aid), key, validate=valid))
        finally:
            lock.unlink(missing_ok=True)

    def mapping(self, aid):
        sources = []
        if self.settings["PersonalAnimeMapping"]:
            sources.append((self.settings["PersonalAnimeMappingUrl"], "personal.xml"))
        sources.append((self.settings["AnimeMappingListUrl"], "mapping.xml"))
        for url, name in sources:
            try:
                root = self.xml(url, name)
                match = root.find(".//anime[@anidbid='%s']" % aid)
                if match is not None:
                    return match
            except (OSError, ValueError, ET.ParseError) as e:
                self.log("Mapping unavailable: " + str(e))
        return ET.Element("anime")

    def json(self, url, *, key=None, headers=None, body=None):
        return json.loads(self.fetch(url, key, headers=headers, body=body, validate=json.loads))

    def tvdb(self, path, language="en"):
        if self.tvdb_auth_failed:
            return None
        try:
            if not self.token:
                result = self.json(TVDB + "login", key="tvdb-auth-v2.json",
                                   headers={"Content-Type": "application/json"},
                                   body=json.dumps({"apikey": TVDB_KEY}).encode())
                self.token = result["token"]
            key = "tvdb-" + hashlib.sha256((path + "|" + language).encode()).hexdigest() + ".json"
            return self.json(TVDB + path, key=key, headers={
                "Authorization": "Bearer " + self.token, "Accept-Language": language}).get("data")
        except (OSError, ValueError, KeyError) as e:
            if not self.token:
                self.tvdb_auth_failed = True
            self.log("TVDB v2 unavailable: " + str(e))
            return None

    def tmdb(self, path):
        try:
            return self.json(TMDB + path + "?" + urlencode({"api_key": TMDB_KEY}),
                             key="tmdb-" + hashlib.sha256(path.encode()).hexdigest() + ".json")
        except (OSError, ValueError) as e:
            self.log("TMDB unavailable: " + str(e))
            return {}
