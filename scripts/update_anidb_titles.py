#!/usr/bin/env python3
"""Rename AniDB TV shows in Kodi without rescanning episodes (v1.0.1)."""

import argparse
import base64
import gzip
import io
import json
import os
from collections import Counter
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
import re
import sys
from time import monotonic
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

TITLES_URL = "https://raw.githubusercontent.com/Anime-Lists/anime-lists/master/animetitles.xml"
KODI_URL = "http://127.0.0.1:8080/jsonrpc"
FIELDS = ["title", "file", "uniqueid"]
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
MAX_XML_BYTES = 64 * 1024 * 1024


STARTED = monotonic()

def progress(message):
    print(f"[{monotonic() - STARTED:6.1f}s] {message}", file=sys.stderr, flush=True)


class Kodi:
    def __init__(self, url, user=None, password=None, timeout=60):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
            raise ValueError("Use an HTTP(S) JSON-RPC URL without embedded credentials")
        self.url = url
        self.timeout = timeout
        self.headers = {"Content-Type": "application/json"}
        if user is not None:
            encoded = base64.b64encode(f"{user}:{password or ''}".encode()).decode()
            self.headers["Authorization"] = "Basic " + encoded

    def call(self, method, **params):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        request = Request(self.url, json.dumps(payload).encode(), self.headers)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                result = json.load(response)
        except OSError as error:
            raise RuntimeError(f"{method}: {error}") from error
        if "error" in result:
            raise RuntimeError(f"{method}: {result['error']}")
        if "result" not in result:
            raise RuntimeError(f"{method}: missing JSON-RPC result")
        return result["result"]

    def shows(self):
        result = self.call("VideoLibrary.GetTVShows", properties=FIELDS)
        return result.get("tvshows", [])

    def directories(self, source):
        result = self.call("Files.GetDirectory", directory=source, media="files")
        return {path_key(item["file"]) for item in result.get("files", [])
                if item.get("filetype") == "directory" and item.get("file")}

    def details(self, tvshowid):
        return self.call("VideoLibrary.GetTVShowDetails", tvshowid=tvshowid,
                         properties=FIELDS)["tvshowdetails"]

    def set_title(self, tvshowid, title):
        result = self.call("VideoLibrary.SetTVShowDetails", tvshowid=tvshowid, title=title)
        if result != "OK":
            raise RuntimeError(f"Unexpected SetTVShowDetails result: {result!r}")


def path_key(value):
    return unquote(value).rstrip("/")


def anidb_id(show):
    value = (show.get("uniqueid") or {}).get("anidb")
    return str(value) if re.fullmatch(r"[0-9]+", str(value)) else None


def read_titles(path, language, fallback_main, timeout=90):
    if path:
        progress("Reading local AniDB title list...")
        with open(path, "rb") as stream:
            data = stream.read(MAX_XML_BYTES + 1)
    else:
        progress("Downloading AniDB title list from GitHub...")
        with urlopen(TITLES_URL, timeout=timeout) as stream:
            parts = []
            size = 0
            next_report = 4 * 1024 * 1024
            while size <= MAX_XML_BYTES:
                chunk = stream.read(min(1024 * 1024, MAX_XML_BYTES + 1 - size))
                if not chunk:
                    break
                parts.append(chunk)
                size += len(chunk)
                if size >= next_report:
                    progress(f"Downloaded {size / (1024 * 1024):.1f} MiB...")
                    next_report += 4 * 1024 * 1024
            data = b"".join(parts)
    progress(f"Title list received: {len(data) / (1024 * 1024):.1f} MiB; parsing...")
    if len(data) > MAX_XML_BYTES:
        raise ValueError("Title list exceeds size limit")
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(MAX_XML_BYTES + 1)
        if len(data) > MAX_XML_BYTES:
            raise ValueError("Decompressed title list exceeds size limit")
    titles = parse_titles(data, language, fallback_main)
    progress(f"Parsed {len(titles)} usable titles.")
    return titles


def parse_titles(data, language="en", fallback_main=False):
    """Select the first best-ranking title in the requested language."""
    root = ET.fromstring(data)
    if root.tag != "animetitles":
        raise ValueError("Expected an AniDB animetitles XML list")
    result = {}
    for anime in root.findall("anime"):
        aid = anime.get("aid")
        candidates = []
        for title in anime.findall("title"):
            name = (title.text or "").strip()
            if not name:
                continue
            kind = title.get("type")
            lang = title.get(XML_LANG, "").lower()
            if lang == language.lower() and kind in ("official", "syn", "synonym", "main"):
                rank = {"official": 0, "syn": 1, "synonym": 1, "main": 2}[kind]
            elif kind == "main" and fallback_main:
                rank = 3
            else:
                continue
            candidates.append((rank, name))
        if aid and candidates:
            result[aid] = min(candidates, key=lambda item: item[0])[1]
    if not result:
        raise ValueError("No titles found for the selected language; check the XML and language")
    return result


def plan_changes(shows, directories, titles, aids=()):
    plan = []
    skipped = Counter()
    for show in shows:
        aid = anidb_id(show)
        if not aid or (aids and aid not in aids):
            skipped["other/no AniDB ID"] += 1
            continue
        file = show.get("file") or ""
        if path_key(file) not in directories:
            skipped["not an existing folder in selected source"] += 1
            continue
        current = show.get("title")
        if not isinstance(current, str) or not current:
            skipped["missing current title"] += 1
            continue
        new = titles.get(aid)
        if not new:
            skipped["no suitable title"] += 1
            continue
        if new == current:
            skipped["already correct"] += 1
            continue
        plan.append({"tvshowid": show["tvshowid"], "aid": aid, "file": file,
                     "old": current, "new": new})
    return plan, skipped


def write_backup(path, source, language, changes):
    record = {"format": 1, "source": source, "language": language,
              "created": datetime.now(timezone.utc).isoformat(), "changes": changes}
    # Refuse to overwrite any previous backup, including after a partial run.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_backup(path):
    with open(path, encoding="utf-8") as stream:
        record = json.load(stream)
    if record.get("format") != 1 or not isinstance(record.get("source"), str):
        raise ValueError("Unsupported backup format")
    changes = record["changes"]
    if not isinstance(changes, list):
        raise ValueError("Invalid backup changes")
    for item in changes:
        if (not isinstance(item.get("tvshowid"), int) or
                not re.fullmatch(r"[0-9]+", str(item.get("aid"))) or
                any(not isinstance(item.get(k), str) or not item[k] for k in ("file", "old", "new"))):
            raise ValueError("Invalid backup entry")
    return record


def change_titles(kodi, plan, directories, restore=False, dry_run=False):
    """Use optimistic identity/title guards; never touch a conflicting item."""
    failures = 0
    for number, row in enumerate(plan, 1):
        progress(f"{number}/{len(plan)} AniDB {row['aid']}: reading current Kodi details...")
        expected, target = (row["new"], row["old"]) if restore else (row["old"], row["new"])
        try:
            current = kodi.details(row["tvshowid"])
            if (anidb_id(current) != row["aid"] or
                    path_key(current.get("file") or "") != path_key(row["file"]) or
                    path_key(row["file"]) not in directories):
                raise RuntimeError("AniDB ID/path changed or folder is no longer in the source")
            if current.get("title") == target:
                print(f"Already set: {target}")
                continue
            if current.get("title") != expected:
                raise RuntimeError("Title changed since plan/backup; not overwriting")
            if dry_run:
                print(f"{expected} -> {target}")
                continue
            progress(f"{number}/{len(plan)} AniDB {row['aid']}: writing title...")
            kodi.set_title(row["tvshowid"], target)
            progress(f"{number}/{len(plan)} AniDB {row['aid']}: verifying title...")
            if kodi.details(row["tvshowid"]).get("title") != target:
                raise RuntimeError("Kodi did not return the requested title after update")
            print(f"Updated: {expected} -> {target}")
        except Exception as error:
            failures += 1
            print(f"Skipped/error (AniDB {row['aid']}): {error}", file=sys.stderr)
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="1.0.1")
    parser.add_argument("--url", default=KODI_URL)
    parser.add_argument("--rpc-timeout", type=float, default=60, help="Kodi HTTP timeout in seconds")
    parser.add_argument("--download-timeout", type=float, default=90, help="Title-list HTTP timeout in seconds")
    parser.add_argument("--user", default=os.environ.get("KODI_USER"),
                        help="Kodi HTTP user; password prompted or read from KODI_PASSWORD")
    parser.add_argument("--source", help="Exact Kodi source folder, e.g. smb://server/share/Anime/")
    parser.add_argument("--language", default="en")
    parser.add_argument("--titles-file", help="Use a local AniDB title-list XML or gzip instead of downloading")
    parser.add_argument("--fallback-main", action="store_true", help="Use main title even if language differs")
    parser.add_argument("--aid", action="append", default=[], help="Limit to AniDB ID (repeatable)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="Preview only (default)")
    modes.add_argument("--apply", action="store_true", help="Actually change Kodi titles")
    parser.add_argument("--backup", help="New rollback JSON file for apply")
    parser.add_argument("--restore", help="Restore from previous backup; use --apply to execute")
    args = parser.parse_args()
    if args.rpc_timeout <= 0 or args.download_timeout <= 0:
        parser.error("Timeouts must be positive")
    if not args.source and not args.restore:
        parser.error("--source is required unless restoring a backup")
    if args.restore and (args.aid or args.backup or args.titles_file or args.fallback_main):
        parser.error("--restore cannot be combined with planning options")

    try:
        password = os.environ.get("KODI_PASSWORD")
        if args.user is not None and password is None:
            password = getpass("Kodi HTTP password: ")
        kodi = Kodi(args.url, args.user, password, args.rpc_timeout)
        if args.restore:
            record = read_backup(args.restore)
            if args.source and path_key(args.source) != path_key(record["source"]):
                raise ValueError("Specified source differs from backup")
            progress("Reading source directories from Kodi for restore...")
            directories = kodi.directories(record["source"])
            progress(f"Found {len(directories)} directories.")
            return int(bool(change_titles(kodi, record["changes"], directories,
                                          restore=True, dry_run=not args.apply)))

        progress("Reading source directories from Kodi (Files.GetDirectory)...")
        directories = kodi.directories(args.source)
        progress(f"Found {len(directories)} directories.")
        if not directories:
            raise ValueError("No readable subdirectories in the source; no changes made")
        progress("Reading TV shows from Kodi (VideoLibrary.GetTVShows)...")
        shows = kodi.shows()
        progress(f"Read {len(shows)} TV shows.")
        titles = read_titles(args.titles_file, args.language, args.fallback_main, args.download_timeout)
        progress("Matching titles and building the change plan...")
        plan, skipped = plan_changes(shows, directories, titles, args.aid)
        for row in plan:
            print(f"[AniDB {row['aid']}] {row['old']} -> {row['new']}")
        print(f"Planned: {len(plan)}; skipped: {dict(skipped)}", flush=True)
        if not args.apply or not plan:
            print("No changes written.")
            return 0

        backup = Path(args.backup or (
            "anidb-titles-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json"))
        write_backup(backup, args.source, args.language, plan)
        print(f"Rollback file saved: {backup}", flush=True)
        return int(bool(change_titles(kodi, plan, directories)))
    except (OSError, ValueError, RuntimeError, KeyError, ET.ParseError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
