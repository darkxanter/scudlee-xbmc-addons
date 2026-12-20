"""Integrated picker, local XML bridge and scraper chain regression tests."""
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TV = ROOT / "metadata.tvshows.anidb.net.mod"
sys.path.insert(0, str(TV))
from title_overrides import TitleOverrides
from title_service import TitleServer
import title_options
sys.path.pop(0)


class PersistentTitle(unittest.TestCase):
    def test_local_bridge_survives_new_instance_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            overrides = TitleOverrides(tmp)
            # Another instance can read the saved choice, including XML-sensitive characters.
            overrides.set("20098", "A & B <C> 日本語")
            self.assertEqual(TitleOverrides(tmp).get("20098"), "A & B <C> 日本語")
            with TitleServer(TitleOverrides(tmp), port=0) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    url = f"http://127.0.0.1:{server.server_port}/anidb-title/20098"
                    with urlopen(url) as response:
                        data = response.read().decode()
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                    # Exercise the exact XML-scraper extraction regex against the HTTP response.
                    scraper = ET.parse(TV / "anidb.xml").getroot()
                    parser = scraper.find("ParseSavedTitle/RegExp")
                    expression = parser.find("expression").text
                    result = re.search(expression, data).expand(parser.get("output"))
                    self.assertEqual(ET.fromstring(result).findtext("title"), "A & B <C> 日本語")
                    overrides.clear("20098")
                    with urlopen(url) as response:
                        data = response.read().decode()
                    result = re.search(expression, data).expand(parser.get("output"))
                    self.assertIsNone(ET.fromstring(result).find("title"))
                    self.assertIsNone(TitleOverrides(tmp).get("20098"))
                finally:
                    server.shutdown()
                    thread.join()
            with self.assertRaises(ValueError):
                overrides.set("../bad", "name")

    def test_manifest_and_scraper_order(self):
        manifest = ET.parse(TV / "addon.xml").getroot()
        extensions = manifest.findall("extension")
        self.assertEqual(extensions[0].get("point"), "xbmc.metadata.scraper.tvshows")
        self.assertTrue(any(e.get("point") == "kodi.context.item" for e in extensions))
        self.assertTrue(any(e.get("point") == "xbmc.service" for e in extensions))
        self.assertGreaterEqual(tuple(map(int, manifest.get("version").split("."))), (2, 6, 0))
        chain = ET.parse(TV / "anidb.xml").getroot().find("GetDetails/RegExp").findall("RegExp")
        outputs = [e.get("output", "") for e in chain]
        normal = next(i for i, out in enumerate(outputs) if "GetTitleByIDChain" in out)
        override = next(i for i, out in enumerate(outputs) if "ParseSavedTitle" in out)
        self.assertGreater(override, normal)
        self.assertIn("http://127.0.0.1:18764/", outputs[override])
        self.assertNotIn("cache=", outputs[override])
        index = ET.parse(ROOT / "addons.xml").getroot()
        self.assertIsNone(index.find("addon[@id='context.anidb.titlepicker']"))

    def test_integrated_picker_pins_current_title_and_reset(self):
        state = {"tvshowid": 7, "title": "Selected", "file": "smb://server/Anime/Title/",
                 "uniqueid": {"anidb": "20098"}}
        calls = []
        tag = SimpleNamespace(getMediaType=lambda: "tvshow", getDbId=lambda: 7,
                              getPath=lambda: state["file"])
        item = SimpleNamespace(getVideoInfoTag=lambda: tag, getPath=lambda: state["file"])
        dialog = SimpleNamespace(select=lambda *a: 0, yesno=lambda *a: True,
                                 ok=lambda *a: None, notification=lambda *a: None)

        def execute(payload):
            req = json.loads(payload)
            method, params = req["method"], req["params"]
            if method == "VideoLibrary.GetTVShowDetails":
                result = {"tvshowdetails": dict(state)}
            elif method == "VideoLibrary.SetTVShowDetails":
                state["title"] = params["title"]
                calls.append((method, params))
                result = "OK"
            elif method == "VideoLibrary.RefreshTVShow":
                calls.append((method, params))
                result = "OK"
            else:
                raise AssertionError(method)
            return json.dumps({"result": result})

        with tempfile.TemporaryDirectory() as tmp:
            addon = SimpleNamespace(getLocalizedString=lambda id_: (
                "{old} -> {new}" if id_ == 32005 else str(id_)), getAddonInfo=lambda _: tmp)
            modules = {"xbmc": SimpleNamespace(executeJSONRPC=execute, executebuiltin=lambda _: None),
                       "xbmcaddon": SimpleNamespace(Addon=lambda: addon),
                       "xbmcgui": SimpleNamespace(Dialog=lambda: dialog),
                       "xbmcvfs": SimpleNamespace(translatePath=lambda path: path),
                       "title_options": title_options, "title_overrides": sys.modules["title_overrides"]}
            spec = importlib.util.spec_from_file_location("integrated_context", TV / "title_context.py")
            context = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, modules), patch.object(sys, "listitem", item, create=True), patch.object(sys, "argv", ["title_context.py"]):
                spec.loader.exec_module(context)
                store = TitleOverrides(tmp)
                context.load_options = lambda aid, _: [("Selected", "en", "synonym")]
                context.run()
                self.assertEqual(store.get("20098"), "Selected")
                self.assertEqual(calls, [])
                context.load_options = lambda aid, _: [("Other", "en", "synonym")]
                context.run()
                self.assertEqual(store.get("20098"), "Other")
                self.assertEqual(state["title"], "Other")
                self.assertEqual(calls[-1], ("VideoLibrary.SetTVShowDetails", {"tvshowid": 7, "title": "Other"}))
                sys.argv.append("reset")
                context.run()
                self.assertIsNone(store.get("20098"))
                self.assertEqual(calls[-1], ("VideoLibrary.RefreshTVShow",
                                            {"tvshowid": 7, "ignorenfo": False, "refreshepisodes": False}))


if __name__ == "__main__":
    unittest.main()
