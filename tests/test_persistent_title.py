"""Integrated picker, direct persistent overrides and scraper registration regression tests."""
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TV = ROOT / "metadata.tvshows.anidb.net.mod"
sys.path.insert(0, str(TV))
from title_overrides import TitleOverrides
import title_options
import anidb_model
import anidb_client
sys.path.pop(0)


class PersistentTitle(unittest.TestCase):
    def test_direct_json_survives_new_instance_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            overrides = TitleOverrides(tmp)
            overrides.set("20098", "A & B <C> 日本語")
            self.assertEqual(TitleOverrides(tmp).get("20098"), "A & B <C> 日本語")
            overrides.clear("20098")
            self.assertIsNone(TitleOverrides(tmp).get("20098"))
            with self.assertRaises(ValueError):
                overrides.set("../bad", "name")

    def test_manifest_and_scraper_registration(self):
        manifest = ET.parse(TV / "addon.xml").getroot()
        extensions = manifest.findall("extension")
        self.assertEqual(extensions[0].get("point"), "xbmc.metadata.scraper.tvshows")
        self.assertEqual(extensions[0].get("library"), "scraper.py")
        self.assertTrue(any(e.get("point") == "kodi.context.item" for e in extensions))
        self.assertFalse(any(e.get("point") == "xbmc.service" for e in extensions))
        self.assertFalse((TV / "title_service.py").exists())
        self.assertEqual(manifest.get("version"), "3.0.1")
        for node in manifest.findall(".//visible"):
            self.assertNotIn("String.IsEmpty(ListItem.DBTYPE)", node.text)
        index = ET.parse(ROOT / "addons.xml").getroot()
        self.assertIsNone(index.find("addon[@id='context.anidb.titlepicker']"))

    def test_integrated_picker_pins_current_title_and_reset(self):
        self.check_reset("success")

    def test_reset_keeps_override_on_kodi_error(self):
        self.check_reset("rpc_error")

    def test_reset_keeps_override_on_unconfirmed_update(self):
        self.check_reset("unconfirmed")

    def test_reset_keeps_override_on_lookup_error(self):
        self.check_reset("lookup_error")

    def test_reset_refuses_changed_identity(self):
        self.check_reset("changed_id")

    def test_reset_refuses_changed_path(self):
        self.check_reset("changed_path")

    def test_reset_uses_language_preference(self):
        self.check_reset("language")

    def test_reset_keeps_override_without_title(self):
        self.check_reset("no_title")

    def test_reset_refuses_changed_title(self):
        self.check_reset("changed_title")

    def test_reset_cancellation(self):
        self.check_reset("cancel")

    def test_reset_already_automatic(self):
        self.check_reset("same_title")

    def check_reset(self, scenario):
        state = {"tvshowid": 7, "title": "Selected", "file": "smb://server/Anime/Title/",
                 "uniqueid": {"anidb": "20098"}}
        calls = []
        errors = []
        notifications = []
        reset = False
        lookups = []
        tag = SimpleNamespace(getMediaType=lambda: "tvshow", getDbId=lambda: 7,
                              getPath=lambda: state["file"])
        item = SimpleNamespace(getVideoInfoTag=lambda: tag, getPath=lambda: state["file"])
        dialog = SimpleNamespace(select=lambda *a: 0, yesno=lambda *a: not (reset and scenario == "cancel"),
                                 ok=lambda *a: errors.append(a), notification=lambda *a: notifications.append(a))

        def execute(payload):
            req = json.loads(payload)
            method, params = req["method"], req["params"]
            if method == "VideoLibrary.GetTVShowDetails":
                result = {"tvshowdetails": dict(state)}
            elif method == "VideoLibrary.SetTVShowDetails":
                calls.append((method, params))
                if reset and scenario == "rpc_error":
                    return json.dumps({"error": "failed"})
                if not (reset and scenario == "unconfirmed"):
                    state["title"] = params["title"]
                result = "OK"
            else:
                raise AssertionError(method)
            return json.dumps({"result": result})

        with tempfile.TemporaryDirectory() as tmp:
            addon = SimpleNamespace(getLocalizedString=lambda id_: (
                "{old} -> {new}" if id_ == 32005 else str(id_)), getAddonInfo=lambda _: tmp, getSetting=lambda k: {"OfficialName": "true", "OfficialLanguage": "en"}.get(k, ""))
            modules = {"xbmc": SimpleNamespace(executeJSONRPC=execute, executebuiltin=lambda _: None, log=lambda *a: None, LOGWARNING=2),
                       "xbmcaddon": SimpleNamespace(Addon=lambda *args: addon),
                       "xbmcgui": SimpleNamespace(Dialog=lambda: dialog), "xbmcplugin": SimpleNamespace(),
                       "xbmcvfs": SimpleNamespace(translatePath=lambda path: path),
                       "title_options": title_options, "title_overrides": sys.modules["title_overrides"],
                       "anidb_model": anidb_model, "anidb_client": anidb_client}
            spec = importlib.util.spec_from_file_location("integrated_context", TV / "title_context.py")
            context = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, modules), patch.object(sys, "listitem", item, create=True), patch.object(sys, "argv", ["title_context.py"]):
                sys.path.insert(0, str(TV))
                try:
                    spec.loader.exec_module(context)
                finally:
                    sys.path.pop(0)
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
                reset = True
                calls.clear()
                notifications.clear()

                def anime(aid):
                    lookups.append(aid)
                    self.assertEqual(aid, "20098")
                    if scenario == "lookup_error":
                        raise OSError("offline")
                    if scenario == "changed_id":
                        state["uniqueid"] = {"anidb": "999"}
                    if scenario == "changed_path":
                        state["file"] = "smb://other/path/"
                    if scenario == "no_title":
                        return ET.fromstring('<anime id="20098"><titles/></anime>')
                    if scenario == "changed_title":
                        state["title"] = "Concurrent edit"
                    return ET.fromstring('<anime id="20098"><titles>'
                        '<title type="main" xml:lang="x-jat">Romanized</title>'
                        '<title type="official" xml:lang="en">Automatic</title>'
                        '</titles></anime>')

                automatic = "Other" if scenario == "same_title" else "Automatic"
                mapping = ET.fromstring('<anime><supplemental-info replace="true">'
                                        f'<title>{automatic}</title></supplemental-info></anime>')
                if scenario in ("language", "no_title"):
                    mapping = ET.Element("anime")
                context.Client = lambda *a: SimpleNamespace(anime=anime, mapping=lambda aid: mapping)
                context.run()
                if scenario in ("success", "same_title", "language"):
                    self.assertIsNone(store.get("20098"))
                    self.assertEqual(state["title"], automatic)
                    self.assertEqual(calls, [] if scenario == "same_title" else [
                        ("VideoLibrary.SetTVShowDetails", {"tvshowid": 7, "title": automatic})])
                    self.assertEqual(errors, [])
                    self.assertEqual(notifications[-1][-1], "32023")
                else:
                    self.assertEqual(store.get("20098"), "Other")
                    self.assertEqual(notifications, [])
                    if scenario != "cancel":
                        self.assertTrue(errors)
                    if scenario not in ("rpc_error", "unconfirmed"):
                        self.assertEqual(calls, [])
                self.assertEqual(lookups, [] if scenario == "cancel" else ["20098"])


if __name__ == "__main__":
    unittest.main()
