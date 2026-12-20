import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "context.anidb.titlepicker"
sys.path.insert(0, str(ADDON))
from titles import title_options, find_show
sys.path.pop(0)

DUMP = b"""<animetitles><anime aid="20098">
<title xml:lang="ja" type="main">Original</title>
<title xml:lang="en" type="syn">English One</title>
<title xml:lang="en" type="synonym">English Two</title>
<title xml:lang="ru" type="official">Russian</title>
</anime></animetitles>"""
API = b"""<anime id="20098"><titles>
<title type="main" xml:lang="ja">Original</title>
<title type="synonym" xml:lang="en">English One</title>
<title type="synonym" xml:lang="en">English Two</title>
</titles><episodes><episode><title xml:lang="en">Episode</title></episode></episodes></anime>"""


class Options(unittest.TestCase):
    def test_synonyms_without_official(self):
        self.assertEqual(title_options(DUMP, "20098")[:2],
                         [("English One", "en", "synonym"), ("English Two", "en", "synonym")])
        self.assertEqual(title_options(API, "20098")[:2], title_options(DUMP, "20098")[:2])
        self.assertNotIn("Episode", [option[0] for option in title_options(API, "20098")])
        self.assertEqual(title_options(DUMP, "1"), [])
        self.assertEqual(title_options(API, "1"), [])

    def test_path_matching_is_exact_and_unique(self):
        row = {"file": "smb://server/Anime/Title%20One/", "tvshowid": 1}
        self.assertEqual(find_show([row], ["smb://server/Anime/Title One"]), row)
        self.assertIsNone(find_show([row], ["smb://server/Anime/Title One/Season 1"]))
        self.assertIsNone(find_show([row, dict(row, tvshowid=2)], [row["file"]]))


class ContextMenu(unittest.TestCase):
    def test_context_selection_and_cancel(self):
        for in_library in (False, True):
            with self.subTest(in_library=in_library):
                state = {"tvshowid": 7, "title": "Original", "file": "smb://server/Anime/Title/",
                         "uniqueid": {"anidb": "20098"}}
                calls = []
                notifications = []
                selections = iter([0, 1])  # English group, second synonym.
                dialog = SimpleNamespace(select=lambda *a: next(selections), yesno=lambda *a: True,
                                         ok=lambda *a: None, notification=lambda *a: notifications.append(a))
                tag = SimpleNamespace(getMediaType=lambda: "tvshow" if in_library else "",
                                      getDbId=lambda: 7 if in_library else -1, getPath=lambda: state["file"])
                item = SimpleNamespace(getVideoInfoTag=lambda: tag, getPath=lambda: state["file"])

                def execute(payload):
                    req = json.loads(payload)
                    method, params = req["method"], req["params"]
                    if method == "VideoLibrary.GetTVShows":
                        result = {"tvshows": [dict(state)]}
                    elif method == "VideoLibrary.GetTVShowDetails":
                        result = {"tvshowdetails": dict(state)}
                    elif method == "VideoLibrary.SetTVShowDetails":
                        calls.append(params)
                        state["title"] = params["title"]
                        result = "OK"
                    else:
                        raise AssertionError(method)
                    return json.dumps({"result": result})

                addon = SimpleNamespace(getLocalizedString=lambda id_: (
                    "{old} -> {new}" if id_ == 32005 else str(id_)))
                modules = {"xbmc": SimpleNamespace(executeJSONRPC=execute, executebuiltin=lambda _: None),
                           "xbmcaddon": SimpleNamespace(Addon=lambda: addon),
                           "xbmcgui": SimpleNamespace(Dialog=lambda: dialog),
                           "xbmcvfs": SimpleNamespace(),
                           "titles": sys.modules["titles"]}
                spec = importlib.util.spec_from_file_location("anidb_context", ADDON / "context.py")
                context = importlib.util.module_from_spec(spec)
                with patch.dict(sys.modules, modules), patch.object(sys, "listitem", item, create=True):
                    spec.loader.exec_module(context)
                    context.load_options = lambda aid, _: title_options(DUMP, aid)
                    context.run()
                    self.assertEqual(calls, [{"tvshowid": 7, "title": "English Two"}])
                    self.assertEqual(state["title"], "English Two")
                    self.assertTrue(notifications)
                    dialog.select = lambda *a: -1
                    context.run()
                    self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
