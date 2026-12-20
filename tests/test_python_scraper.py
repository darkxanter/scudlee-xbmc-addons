"""Kodi API contract tests with recorded-format local fixtures, no network."""
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TV = ROOT / "metadata.tvshows.anidb.net.mod"
sys.path.insert(0,str(TV))
from anidb_model import *
from title_overrides import TitleOverrides
from anidb_client import API
sys.path.pop(0)

ANIME = ET.fromstring("""<anime id="20098"><titles>
<title xml:lang="x-jat" type="main">Romanized</title>
<title xml:lang="en" type="synonym">English Alias</title>
<title xml:lang="en" type="official">English Official</title>
</titles><startdate>2024-01-01</startdate><description>Story</description><picture>poster.jpg</picture>
<ratings><temporary count="42">8.1</temporary><permanent count="30">7.9</permanent></ratings>
<creators><name type="Direction">Director</name><name type="Animation Work">Studio</name><name type="Original Work">Writer</name></creators>
<tags><tag id="1" parentid="2611" weight="500" localspoiler="false"><name>action</name></tag>
<tag id="2" parentid="2609"><name>manga</name></tag></tags>
<characters><character type="main character in"><name>Hero</name><seiyuu picture="actor.jpg">Actor</seiyuu></character></characters>
<episodes><episode id="100"><epno type="1">1</epno><length>24</length><airdate>2024-01-01</airdate><rating votes="5">8.2</rating><title xml:lang="en">Pilot</title></episode>
<episode id="101"><epno type="2">S1</epno><title xml:lang="en">Special</title></episode>
<episode id="102"><epno type="3">C2</epno><title xml:lang="en">Credits</title></episode></episodes></anime>""")
MAPPING = ET.fromstring("""<anime anidbid="20098" tvdbid="555" defaulttvdbseason="2" episodeoffset="12">
<mapping-list><mapping anidbseason="0" tvdbseason="0">;1-4;</mapping></mapping-list>
<before>;1-3;</before><supplemental-info replace="true"><title>Custom Mapping</title></supplemental-info>
</anime>""")
DUMP = ET.fromstring("""<animetitles><anime aid="20098"><title xml:lang="x-jat" type="main">Romanized</title><title xml:lang="en" type="syn">English Alias</title></anime></animetitles>""")


class FakeTag:
    def __init__(self): self.values = {}
    def __getattr__(self,name):
        return lambda *args, **kw: self.values.update({name:(args,kw)})


class FakeItem:
    def __init__(self, **kw): self.kw=kw; self.tag=FakeTag(); self.properties={}
    def getVideoInfoTag(self): return self.tag
    def setProperty(self,key,value): self.properties[key]=value
    def setAvailableFanart(self,fanart): self.fanart=fanart


class TestPython(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls=[]
        modules={"xbmc":SimpleNamespace(log=lambda *a:None,LOGWARNING=2,Actor=lambda *a:a),
                 "xbmcaddon":SimpleNamespace(),"xbmcvfs":SimpleNamespace(),
                 "xbmcgui":SimpleNamespace(ListItem=FakeItem),
                 "xbmcplugin":SimpleNamespace(
                     addDirectoryItem=lambda *a:self.calls.append(("add",a)),
                     endOfDirectory=lambda *a,**kw:self.calls.append(("end",a)),
                     setResolvedUrl=lambda *a:self.calls.append(("result",a)))}
        self.patcher=patch.dict(sys.modules,modules); self.patcher.start()
        self.addCleanup(self.patcher.stop)
        sys.path.insert(0,str(TV))
        try: self.mod=importlib.import_module("scraper")
        finally: sys.path.pop(0)
        self.addCleanup(sys.modules.pop,"scraper",None)
        self.settings=self.mod.read_settings(SimpleNamespace(getSetting=lambda k:""),
            {"OfficialName":True,"OfficialLanguage":"en","UseTags":True,"SourceTags":True})
        self.client=SimpleNamespace(anime=lambda aid:ANIME,mapping=lambda aid:ET.fromstring(ET.tostring(MAPPING)),
          titles=lambda:DUMP,tvdb=lambda *args: [],tmdb=lambda *args:{})
        self.store=TitleOverrides(self.tmp.name)
        self.scraper=self.mod.Scraper(self.settings,self.client,self.store)

    def test_settings_and_search(self):
        self.assertEqual(self.settings["OfficialName"],True)
        self.assertEqual(self.scraper.search("English Alias","")[0][0],"20098")
        self.assertEqual(title_pair(DUMP.find("anime"), self.settings)[0],"English Alias")
        self.assertEqual(title_pair(ANIME.find("titles"),self.settings)[0],"English Official")

    def test_legacy_guide_and_show_id_override(self):
        self.store.set("20098","Selected & 日本語")
        self.mod.dispatch(1,{"action":"getdetails","url":API+"20098"},self.scraper)
        _,args=self.calls[-1]; self.assertTrue(args[1])
        tag=args[2].tag.values
        self.assertEqual(tag["setTitle"][0],("Selected & 日本語",))
        self.assertEqual(tag["setUniqueIDs"][0],({"anidb":"20098","tvdb":"555"},"anidb"))
        guide=tag["setEpisodeGuide"][0][0]
        self.assertEqual(ET.fromstring(guide).findtext("url"),API+"20098")
        self.assertEqual(aid_from(guide),"20098")
        self.assertEqual(tag["setGenres"][0],(["Action"],))
        self.assertEqual(tag["setTags"][0],(["Original Work: Manga"],))
        self.assertEqual(tag["setRating"][0],(8.1,42,"anidb",True))
        self.store.clear("20098")
        self.assertEqual(self.scraper.show("20098")["title"],"Custom Mapping")

    def test_episode_numbering_and_details(self):
        self.mod.dispatch(1,{"action":"getepisodelist","url":API+"20098"},self.scraper)
        items=[args for action,args in self.calls if action=="add"]
        self.assertEqual([a[2].tag.values["setSeason"][0][0] for a in items],[1,0,0])
        self.assertEqual([a[2].tag.values["setEpisode"][0][0] for a in items],[1,1,102])
        self.mod.dispatch(1,{"action":"getepisodedetails","url":items[0][1]},self.scraper)
        tag=self.calls[-1][1][2].tag.values
        self.assertEqual(tag["setUniqueIDs"][0],({"anidb":"100"},"anidb"))
        self.assertEqual(tag["setDuration"][0],(1440,))
        self.assertEqual(self.scraper.episode("20098","101")["sort"],(1,3))
        self.assertEqual(mapped_numbers(MAPPING,1,1),("2",[13]))
        self.assertEqual(mapped_numbers(MAPPING,0,1),("0",[4]))

    def test_nfo_legacy_and_modern(self):
        for value in ("https://anidb.net/anime/20098","http://anidb.net/perl-bin/animedb.pl?show=anime&aid=20098"):
            self.calls.clear()
            self.mod.dispatch(1,{"action":"NfoUrl","nfo":value},self.scraper)
            self.assertEqual(self.calls[0][1][1],API+"20098")

if __name__=="__main__": unittest.main()
