"""Kodi 21 Python TV scraper entry point; no service or library database writes."""
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlencode
from xml.etree import ElementTree as ET

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

from anidb_client import Client, API, IMAGE
from anidb_model import (aid_from, title_pair, supplemental_title, find_titles, ep_number, ep_title,
                        episode_guide, episode_ids, episode_url, mapped_numbers,
                        reverse_number, genres, tags, plot, creators, cast, val,
                        integer, unique, PIC)
from title_overrides import TitleOverrides

ADDON_ID = "metadata.tvshows.anidb.net.mod"
HERE = Path(__file__).resolve().parent


def log(message):
    xbmc.log("AniDB scraper: " + message, xbmc.LOGWARNING)


def read_settings(addon, path_settings):
    settings = {}
    path_settings = {key.casefold(): value for key,value in path_settings.items()}
    for element in ET.parse(HERE / "resources/settings.xml").iter("setting"):
        key = element.get("id")
        if not key or "default" not in element.attrib:
            continue
        default = element.get("default")
        value = path_settings.get(key.casefold(), addon.getSetting(key) or default)
        if element.get("type") == "bool":
            value = value if isinstance(value, bool) else str(value).lower() == "true"
        elif element.get("type") == "labelenum" and str(value).isdigit():
            # Modern serializer may return an index for label-enum options.
            choices = element.get("values", "").split("|")
            if str(value) not in choices and int(value) < len(choices):
                value = choices[int(value)]
        settings[key] = value
    return settings


class Scraper:
    def __init__(self, settings, client, overrides):
        self.settings = settings
        self.client = client
        self.overrides = overrides

    def search(self, title, year):
        aid = aid_from(title) if not title.strip().isdigit() else None
        if aid:
            anime = self.client.anime(aid)
            return [(aid, title_pair(anime.find("titles"), self.settings)[0], 1.0)]
        allowed = None
        if self.settings["Google"]:
            try:
                response = self.client.fetch("https://www.google.com/search?" + urlencode(
                    {"q": "site:anidb.net " + title, "filter": "0"})).decode("utf-8", "replace")
                allowed = set(re.findall(r"anidb\.net/(?:anime/|a)(\d+)|[?&]aid=(\d+)", response))
                allowed = {a or b for a,b in allowed} or None
            except OSError as error:
                log("Google search unavailable: " + str(error))
        return find_titles(self.client.titles(), title, year, self.settings, allowed)

    def mapping(self, anime, aid):
        mapping = self.client.mapping(aid)
        if mapping.get("tvdbid") or mapping.get("tmdbid") or mapping.get("imdbid"):
            return mapping
        # Legacy fallback: search TVDB for the current title / linked prequel.
        candidates = [anime]
        if self.settings["Prequels"]:
            for relation in anime.findall("relatedanime/anime"):
                if relation.get("type") in ("Prequel", self.settings["AlternativePrequelLinkType"]):
                    try:
                        candidates.append(self.client.anime(relation.get("id")))
                    except (OSError, ValueError, ET.ParseError):
                        pass
                    break
        for candidate in candidates:
            title, original = title_pair(candidate.find("titles"), self.settings)
            for name in unique([title, original]):
                results = self.client.tvdb("search/series?" + urlencode({"name":name})) or []
                for result in results:
                    if str(result.get("seriesName","")).casefold() == name.casefold() and result.get("id"):
                        mapping.set("tvdbid", str(result["id"]))
                        return mapping
        return mapping

    def saved_title(self, aid, default):
        try:
            return self.overrides.get(aid) or default
        except (OSError, ValueError, AttributeError) as error:
            log("Ignoring unreadable title override for " + aid + ": " + str(error))
            return default

    def show(self, aid):
        anime = self.client.anime(aid)
        mapping = self.mapping(anime, aid)
        title, original = title_pair(anime.find("titles"), self.settings)
        writers, directors, animation, work = creators(anime)
        studios = animation or work
        if not self.settings["SingleStudio"]:
            studios = unique(work + animation)
        else:
            # Prefer animation studios as in the legacy scraper.
            preferred = {"A-1 Pictures","AIC","Bee Train","Bones","Brain's Base","Gainax",
                         "Gonzo","J.C.Staff","Kyoto Animation","Madhouse","Manglobe","Nomad",
                         "Production I.G","Shaft","Studio Deen","Studio Pierrot","Sunrise","Xebec","ZEXCS"}
            studios = [next((s for s in studios if s in preferred), studios[0])] if studios else []
        meta = {"type":"tvshow", "title":title, "originaltitle":original,
                "premiered":val(anime,"startdate"), "plot":plot(anime,self.settings["KeepSource"]),
                "genres":genres(anime,self.settings), "tags":tags(anime,self.settings),
                "writers":writers, "directors":directors, "studios":studios,
                "cast":cast(anime,self.settings), "ids":{"anidb":aid}, "art":[],
                "guide":episode_guide(aid)}
        for key in ("tvdb","imdb","tmdb"):
            value = mapping.get(key + "id", "")
            match = re.search(r"tt\d+" if key=="imdb" else r"\d+",value)
            if match and match[0] != "0":
                meta["ids"][key] = match[0]
        if self.settings["GetRatings"]:
            rating = anime.find("ratings/" + ("permanent" if self.settings["RatingType"]=="Weighted" else "temporary"))
            self.rating(meta, rating, "count")
        if val(anime,"picture"):
            meta["art"].append((PIC+val(anime,"picture"),"poster","",-1))
        try:
            self.show_art(meta,mapping)
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            log("Optional artwork skipped: " + str(error))
        supplements = mapping.findall("supplemental-info")
        meta["title"] = supplemental_title(meta["title"], supplements)
        self.supplement(meta, supplements)
        # This always wins, including after supplemental mapping and refresh.
        meta["title"] = self.saved_title(aid, meta["title"])
        return meta

    def rating(self, meta, rating, count):
        if rating is None:
            return
        try:
            meta["rating"] = (float(rating.text), integer(rating.get(count)))
            meta["rating_type"] = "default" if self.settings["OldRatings"] else "anidb"
        except (ValueError, TypeError):
            pass

    def show_art(self, meta, mapping):
        tvdb = mapping.get("tvdbid", "")
        if tvdb.isdigit():
            kinds = ["poster", "season", "seasonwide", "series"]
            if self.settings["Fanarts"]: kinds.append("fanart")
            for kind in kinds:
                entries = []
                for lang in unique([self.settings["OfficialLanguage"],"en"]):
                    entries += self.client.tvdb("series/"+tvdb+"/images/query?keyType="+kind,lang) or []
                entries.sort(key=lambda e: -float((e.get("ratingsInfo") or {}).get("average") or 0))
                for entry in entries:
                    name = entry.get("fileName")
                    if not name: continue
                    preview = entry.get("thumbnail") or ""
                    aspect = {"season":"poster","seasonwide":"banner","series":"banner"}.get(kind,kind)
                    if kind in ("season","seasonwide"):
                        sub = str(entry.get("subKey") or "")
                        # AniDB treats a mapped season as season 1, specials as season 0.
                        season = 0 if sub=="0" else 1
                        if sub not in ("0",mapping.get("defaulttvdbseason","1")): continue
                    else:
                        season = -1
                    meta["art"].append((IMAGE+name.lstrip("/"),aspect,IMAGE+preview.lstrip("/") if preview else "",season))
                    if kind in ("poster","series"):
                        for s in (0,1):
                            meta["art"].append((IMAGE+name.lstrip("/"),aspect,"",s))
        tmdb = mapping.get("tmdbid","")
        if tmdb.isdigit():
            data = self.client.tmdb("movie/"+tmdb+"/images")
            for source, aspect in (("posters","poster"),("backdrops","fanart")):
                if aspect=="fanart" and not self.settings["Fanarts"]: continue
                for art in data.get(source,[]):
                    if art.get("file_path"):
                        path = art["file_path"]
                        meta["art"].append(("https://image.tmdb.org/t/p/original"+path,aspect,
                                            "https://image.tmdb.org/t/p/w500"+path,-1))
        meta["art"] = unique(meta["art"])

    def supplement(self, meta, supplements):
        arrays = {"genre":"genres","tag":"tags","credits":"writers","director":"directors","studio":"studios"}
        scalars = {"originaltitle":"originaltitle","plot":"plot",
                   "premiered":"premiered","aired":"aired","year":"year","runtime":"runtime"}
        for supp in supplements:
            replace = supp.get("replace") in ("true","yes")
            for key,target in scalars.items():
                value = val(supp,key)
                if value and (replace or not meta.get(target)):
                    meta[target] = value
            for key,target in arrays.items():
                values = unique(n.text for n in supp.findall(key))
                if values:
                    meta[target] = values if replace else unique(meta.get(target,[]) + values)
            for actor in supp.findall("actor"):
                if val(actor,"name"):
                    meta["cast"] = unique(meta.get("cast",[]) + [(val(actor,"name"),val(actor,"role"),val(actor,"thumb"))])
            for thumb in supp.findall("thumb"):
                if thumb.text:
                    meta["art"].append((thumb.text,thumb.get("aspect","thumb"),thumb.get("preview",""),integer(thumb.get("season"),-1)))
            if self.settings["Fanarts"]:
                for thumb in supp.findall("fanart/thumb"):
                    if thumb.text:
                        meta["art"].append((thumb.text,"fanart",thumb.get("preview",""),-1))
            if self.settings["GetRatings"] and val(supp,"rating") and (replace or "rating" not in meta):
                try:
                    meta["rating"] = (float(val(supp,"rating")),integer(val(supp,"votes")))
                except ValueError:
                    pass

    def episodes(self, aid):
        anime = self.client.anime(aid)
        for ep in anime.findall("episodes/episode"):
            number = ep_number(ep)
            eid = ep.get("id")
            if number and eid:
                yield (eid, number, ep_title(ep, "en"), val(ep,"airdate"))

    def episode(self, aid, eid):
        anime = self.client.anime(aid)
        ep = anime.find("episodes/episode[@id='%s']" % eid)
        if ep is None or ep_number(ep) is None:
            raise ValueError("Unknown AniDB episode " + eid)
        season, number = ep_number(ep)
        writers,directors,_,_ = creators(anime)
        meta = {"type":"episode","title":ep_title(ep,self.settings["OfficialLanguage"]),
                "season":season,"episode":number,"aired":val(ep,"airdate"),
                "runtime":val(ep,"length"),"writers":writers,"directors":directors,
                "cast":cast(anime,self.settings,eid),"ids":{"anidb":eid},"art":[]}
        if self.settings["GetRatings"]:
            self.rating(meta,ep.find("rating"),"votes")
        if season==0:
            meta["sort"] = (2,number) if number>=100 else (1,4096 if self.settings["SpecialsAtEnd"] else 0)
        mapping = self.client.mapping(aid)
        supplemental = [s for s in mapping.findall("supplemental-episode-info") if s.get("episode") in (str(number),"all")]
        for supp in supplemental:
            # Episode supplements overwrite original values, like legacy XML chains.
            supp.set("replace","true")
        self.supplement(meta,supplemental)
        tvdb = mapping.get("tvdbid","")
        target, numbers = mapped_numbers(mapping,season,number)
        if season==0 and self.settings["SpecialsInside"]:
            before = re.search(r"(?:^|;)"+str(number)+r"-(\d+)(?:;|$)", val(mapping,"before"))
            if before:
                meta["sort"] = (1,int(before[1]))
        if tvdb.isdigit() and (self.settings["ExtraDetails"] or season==0 and self.settings["SpecialsInside"]):
            plots = []
            for n in numbers:
                query = {"absoluteNumber":n} if target=="a" else {"airedSeason":target,"airedEpisode":n}
                path = "series/"+tvdb+"/episodes/query?"+urlencode(query)
                data = None
                for lang in unique([self.settings["OfficialLanguage"],"en"]):
                    results = self.client.tvdb(path,lang) or []
                    if not results: continue
                    episode = results[0]
                    if not data: data = episode
                    if episode.get("overview"):
                        plots.append(episode["overview"]); break
                    if episode.get("id"):
                        details = self.client.tvdb("episodes/"+str(episode["id"]),lang) or {}
                        if details.get("overview"):
                            plots.append(details["overview"]); break
                if not data: continue
                if self.settings["ExtraDetails"]:
                    if data.get("id") and "tvdb" not in meta["ids"]:
                        meta["ids"]["tvdb"] = str(data["id"])
                    if data.get("filename"):
                        meta["art"].append((IMAGE+data["filename"].lstrip("/"),"thumb","",-1))
                if season==0 and self.settings["SpecialsInside"] and not before and target!="a":
                    if data.get("airsBeforeSeason") and data.get("airsBeforeEpisode"):
                        s,e = reverse_number(mapping,data["airsBeforeSeason"],data["airsBeforeEpisode"])
                        if s=="1":
                            meta["sort"]=(1,e)
            if self.settings["ExtraDetails"] and plots:
                meta["plot"] = "\n\n----\n\n".join(unique(plots))
        return meta


def item_for(meta):
    item = xbmcgui.ListItem(label=meta["title"], offscreen=True)
    tag = item.getVideoInfoTag()
    tag.setMediaType(meta["type"])
    tag.setTitle(meta["title"])
    for key, method in (("originaltitle","setOriginalTitle"),("plot","setPlot"),
            ("genres","setGenres"),("tags","setTags"),("writers","setWriters"),
            ("directors","setDirectors"),("studios","setStudios"),("guide","setEpisodeGuide")):
        if meta.get(key):
            getattr(tag,method)(meta[key])
    if meta.get("premiered"):
        date = meta["premiered"]
        if re.match(r"^\d{4}",date): tag.setYear(int(date[:4]))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}",date): tag.setPremiered(date)
    if meta.get("year"): tag.setYear(integer(meta["year"]))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",meta.get("aired","")):
        tag.setFirstAired(meta["aired"])
    if meta.get("runtime"): tag.setDuration(integer(meta["runtime"])*60)
    if meta.get("ids"): tag.setUniqueIDs(meta["ids"],"anidb")
    if "rating" in meta:
        tag.setRating(*meta["rating"],meta.get("rating_type","anidb"),True)
    if meta.get("cast"):
        tag.setCast([xbmc.Actor(name,role,i,thumb) for i,(name,role,thumb) in enumerate(meta["cast"])])
    if "season" in meta:
        tag.setSeason(meta["season"]); tag.setEpisode(meta["episode"])
    if "sort" in meta:
        tag.setSortSeason(meta["sort"][0]); tag.setSortEpisode(meta["sort"][1])
    fanart = []
    for url,aspect,preview,season in unique(meta.get("art",[])):
        if aspect=="fanart":
            fanart.append({"image":url,"preview":preview})
        else:
            tag.addAvailableArtwork(url,aspect,preview,season=season)
    if fanart: item.setAvailableFanart(fanart)
    return item


def dispatch(handle, params, scraper):
    action = params.get("action")
    url = params.get("url","")
    if action=="find":
        for aid,name,score in scraper.search(params.get("title",""),params.get("year","")):
            item = xbmcgui.ListItem(label=name,offscreen=True)
            item.setProperty("relevance",str(score))
            item.getVideoInfoTag().setUniqueID(aid,"anidb",True)
            xbmcplugin.addDirectoryItem(handle,API+aid,item,True)
        xbmcplugin.endOfDirectory(handle,cacheToDisc=False)
    elif action=="NfoUrl":
        aid = aid_from(params.get("nfo",""))
        if aid:
            xbmcplugin.addDirectoryItem(handle,API+aid,xbmcgui.ListItem(label=aid,offscreen=True),True)
        xbmcplugin.endOfDirectory(handle,cacheToDisc=False)
    elif action=="resolveid":
        aid = aid_from(params.get("key",""))
        item = xbmcgui.ListItem(path=API+aid if aid else "",offscreen=True)
        xbmcplugin.setResolvedUrl(handle,bool(aid),item)
    elif action=="getdetails":
        aid = aid_from(url)
        if not aid:
            ids = json.loads(params.get("uniqueIDs","{}") or "{}")
            aid = aid_from(ids.get("anidb"))
        if not aid: raise ValueError("Missing AniDB show ID")
        xbmcplugin.setResolvedUrl(handle,True,item_for(scraper.show(aid)))
    elif action=="getepisodelist":
        aid = aid_from(url)
        if not aid: raise ValueError("Missing AniDB show ID in episode guide")
        for eid,(season,number),title,aired in scraper.episodes(aid):
            item = item_for({"type":"episode","title":title,"season":season,"episode":number,"aired":aired,
                             "ids":{"anidb":eid}})
            xbmcplugin.addDirectoryItem(handle,episode_url(aid,eid),item,False)
        xbmcplugin.endOfDirectory(handle,cacheToDisc=False)
    elif action=="getepisodedetails":
        aid,eid = episode_ids(url)
        xbmcplugin.setResolvedUrl(handle,True,item_for(scraper.episode(aid,eid)))
    else:
        raise ValueError("Unknown scraper action: "+str(action))


def main():
    handle = int(sys.argv[1])
    params = {k:v[0] for k,v in parse_qs(sys.argv[2].lstrip("?")).items()}
    try:
        addon = xbmcaddon.Addon(ADDON_ID)
        settings = read_settings(addon,json.loads(params.get("pathSettings","{}") or "{}"))
        profile = Path(xbmcvfs.translatePath(addon.getAddonInfo("profile")))
        legacy = xbmcvfs.translatePath("special://temp/scrapers/"+ADDON_ID+"/")
        dispatch(handle,params,Scraper(settings,Client(profile,legacy,settings,log),TitleOverrides(profile)))
    except Exception as error:
        log(str(error))
        if params.get("action") in ("find","NfoUrl","getepisodelist"):
            xbmcplugin.endOfDirectory(handle,succeeded=False,cacheToDisc=False)
        else:
            xbmcplugin.setResolvedUrl(handle,False,xbmcgui.ListItem(offscreen=True))


if __name__=="__main__":
    main()
