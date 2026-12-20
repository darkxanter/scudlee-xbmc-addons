"""Choose an AniDB title from Kodi's context menu."""
import json
import os
from pathlib import Path
import sys
import time
from urllib.request import urlopen

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from title_options import MAX_XML_BYTES, TITLES_URL, anidb_id, find_show, path_key, title_options

from title_overrides import TitleOverrides
from anidb_client import Client
from anidb_model import title_pair, supplemental_title
from scraper import read_settings, log

ADDON = xbmcaddon.Addon("metadata.tvshows.anidb.net.mod")
FIELDS = ["title", "file", "uniqueid"]
CACHE_AGE = 24 * 60 * 60


def localize(id_):
    return ADDON.getLocalizedString(id_)


def rpc(method, **params):
    response = json.loads(xbmc.executeJSONRPC(json.dumps(
        {"jsonrpc": "2.0", "method": method, "params": params, "id": 1})))
    if "error" in response or "result" not in response:
        raise RuntimeError(str(response.get("error", "Missing Kodi result")))
    return response["result"]


def show_details(id_):
    return rpc("VideoLibrary.GetTVShowDetails", tvshowid=id_, properties=FIELDS)["tvshowdetails"]


def selected_show(item):
    tag = item.getVideoInfoTag()
    if tag.getMediaType() == "tvshow" and tag.getDbId() > 0:
        return show_details(tag.getDbId())
    # Files view may not expose a library ID. Require an exact, unique path match.
    paths = [item.getPath(), tag.getPath()]
    shows = rpc("VideoLibrary.GetTVShows", properties=FIELDS).get("tvshows", [])
    return find_show(shows, paths)


def read_file(path):
    with path.open("rb") as stream:
        return stream.read(MAX_XML_BYTES + 1)


def cached_options(path, aid):
    try:
        return title_options(read_file(path), aid)
    except (OSError, ValueError, SyntaxError, EOFError):
        return []


def load_options(aid, dialog):
    scraper = Path(xbmcvfs.translatePath("special://temp/scrapers/metadata.tvshows.anidb.net.mod/"))
    # The per-show API cache may contain variants absent from the title dump.
    profile = Path(xbmcvfs.translatePath(ADDON.getAddonInfo("profile")))
    for candidate in (profile / "cache" / (aid + ".xml"), scraper / (aid + ".xml")):
        options = cached_options(candidate, aid)
        if options:
            return options
    cache = profile / "animetitles.xml"
    candidates = (cache, *sorted((profile / "cache").glob("*-animetitles.xml")), scraper / "animetitles.xml")
    stale = []
    for candidate in candidates:
        options = cached_options(candidate, aid)
        if options:
            try:
                if time.time() - candidate.stat().st_mtime < CACHE_AGE:
                    return options
            except OSError:
                pass
            if not stale:
                stale = options
    progress = xbmcgui.DialogProgress()
    progress.create(localize(32000), localize(32004))
    tmp = None
    closed = False
    try:
        with urlopen(ADDON.getSetting("AnimeTitlesUrl") or TITLES_URL, timeout=30) as stream:
            chunks = []
            size = 0
            while size <= MAX_XML_BYTES:
                if progress.iscanceled():
                    return None
                chunk = stream.read(min(1024 * 1024, MAX_XML_BYTES + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                progress.update(min(95, int(size / MAX_XML_BYTES * 100)), localize(32004))
            data = b"".join(chunks)
        options = title_options(data, aid)
        profile.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, cache)
        return options
    except (OSError, ValueError, SyntaxError, EOFError):
        progress.close()
        closed = True
        if stale and dialog.yesno(localize(32000), localize(32017)):
            return stale
        raise
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        if not closed:
            progress.close()


def pick_title(dialog, options, current):
    types = {"official": 32008, "synonym": 32009, "main": 32010, "short": 32011}
    english = [option for option in options if option[1] == "en"]
    if english and len(english) != len(options):
        group = dialog.select(localize(32016), [localize(32015), localize(32014)])
        if group < 0:
            return None
        if group == 0:
            options = english
    labels = []
    for name, lang, kind in options:
        label = f"{name}  [{lang or '?'} · {localize(types.get(kind, 32012))}]"
        if name == current:
            label += f" ({localize(32013)})"
        labels.append(label)
    selected = dialog.select(localize(32000), labels)
    return options[selected][0] if 0 <= selected < len(options) else None


def automatic_title(aid, profile):
    # Context actions have no scraper invocation pathSettings; use the add-on
    # settings. Resolve only this AniDB ID, never search by the current title.
    settings = read_settings(ADDON, {})
    legacy = xbmcvfs.translatePath("special://temp/scrapers/metadata.tvshows.anidb.net.mod/")
    client = Client(profile, legacy, settings, log)
    anime = client.anime(aid)
    title = title_pair(anime.find("titles"), settings)[0]
    title = supplemental_title(title, client.mapping(aid).findall("supplemental-info"))
    if not title.strip():
        raise ValueError("AniDB returned no automatic title")
    return title


def same_show(current, show, aid, title=None):
    return (anidb_id(current) == aid
            and path_key(current.get("file")) == path_key(show.get("file"))
            and current["title"] == (show["title"] if title is None else title))


def reset_title(dialog, show, aid, overrides, profile):
    saved = overrides.get(aid)
    if not saved:
        dialog.notification(localize(32019), localize(32021))
        return
    if not dialog.yesno(localize(32019), localize(32022)):
        return
    try:
        title = automatic_title(aid, profile)
        current = show_details(show["tvshowid"])
        if not same_show(current, show, aid) or overrides.get(aid) != saved:
            dialog.ok(localize(32000), localize(32007))
            return
        if title != current["title"]:
            result = rpc("VideoLibrary.SetTVShowDetails", tvshowid=show["tvshowid"], title=title)
            if result != "OK" or not same_show(show_details(show["tvshowid"]), show, aid, title):
                raise RuntimeError("Kodi did not confirm the automatic title")
        # Only discard the preference after Kodi confirms the title update.
        if overrides.get(aid) != saved:
            raise RuntimeError("Saved title changed during reset")
        overrides.clear(aid)
    except Exception as error:
        dialog.ok(localize(32019), localize(32024).format(error=error))
        return
    xbmc.executebuiltin("Container.Refresh")
    dialog.notification(localize(32019), localize(32023))


def run():
    dialog = xbmcgui.Dialog()
    if getattr(sys, "listitem", None) is not None:
        show = selected_show(sys.listitem)
    else:
        # Settings action fallback when a skin does not show add-on context items.
        shows = rpc("VideoLibrary.GetTVShows", properties=FIELDS).get("tvshows", [])
        shows = sorted((s for s in shows if anidb_id(s)), key=lambda s: s["title"].casefold())
        index = dialog.select(localize(32000), [s["title"] for s in shows])
        if index < 0:
            return
        show = shows[index]
    if not show:
        dialog.ok(localize(32000), localize(32001))
        return
    aid = anidb_id(show)
    if not aid:
        dialog.ok(localize(32000), localize(32002))
        return
    profile = Path(xbmcvfs.translatePath(ADDON.getAddonInfo("profile")))
    overrides = TitleOverrides(profile)
    if "reset" in sys.argv[1:]:
        reset_title(dialog, show, aid, overrides, profile)
        return
    options = load_options(aid, dialog)
    if options is None:
        return
    if not options:
        dialog.ok(localize(32000), localize(32003))
        return
    old = show["title"]
    selected = pick_title(dialog, options, old)
    if selected is None:
        return
    if not dialog.yesno(localize(32000), localize(32005).format(old=old, new=selected)):
        return
    current = show_details(show["tvshowid"])
    if (anidb_id(current) != aid or current["title"] != old or
            path_key(current.get("file")) != path_key(show.get("file"))):
        dialog.ok(localize(32000), localize(32007))
        return
    # Save even when the option is already the current title, to pin it for rescans.
    overrides.set(aid, selected)
    if selected != old:
        try:
            result = rpc("VideoLibrary.SetTVShowDetails", tvshowid=show["tvshowid"], title=selected)
            if result != "OK" or show_details(show["tvshowid"])["title"] != selected:
                raise RuntimeError("Kodi did not confirm the new title")
        except Exception as error:
            dialog.ok(localize(32000), localize(32025).format(error=error))
            return
        xbmc.executebuiltin("Container.Refresh")
    dialog.notification(localize(32000), localize(32020))


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        xbmc.log(f"AniDB Title Picker: {error}", xbmc.LOGERROR)
        xbmcgui.Dialog().ok(localize(32000), localize(32018).format(error=error))
