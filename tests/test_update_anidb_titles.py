import gzip
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scripts.update_anidb_titles import parse_titles, plan_changes, read_titles, path_key

ROOT = Path(__file__).resolve().parents[1]
XML = b"""<animetitles>
<anime aid="18071"><title type="main" xml:lang="x-zht">Douluo Dalu II</title>
<title type="syn" xml:lang="en">Soul Land II</title>
<title xml:lang="en" type="official">Soul Land 2: The Peerless Tang Clan</title></anime>
<anime aid="2"><title type="main" xml:lang="ja">Japanese</title>
<title type="synonym" xml:lang="en">English synonym</title></anime>
<anime aid="3"><title type="main" xml:lang="ja">No English</title></anime>
<anime aid="4"><title type="main" xml:lang="en">English main</title></anime>
</animetitles>"""
SOURCE = "smb://server/share/Anime/"
NEW = "Soul Land 2: The Peerless Tang Clan"


def show(id_, aid, folder, title):
    return {"tvshowid": id_, "uniqueid": {"anidb": str(aid)}, "title": title,
            "file": SOURCE + folder + "/", "playcount": 1}


class Titles(unittest.TestCase):
    def test_selection(self):
        self.assertEqual(parse_titles(XML), {"18071": NEW, "2": "English synonym", "4": "English main"})
        self.assertEqual(parse_titles(XML, fallback_main=True)["3"], "No English")
        self.assertEqual(parse_titles(XML, "ja")["2"], "Japanese")

    def test_gzip(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "titles.xml.gz"
            file.write_bytes(gzip.compress(XML))
            self.assertEqual(read_titles(file, "en", False)["18071"], NEW)

    def test_plan_skips_deleted_outside_and_non_anidb(self):
        shows = [show(1, 18071, "Soul%20Land", "Old"), show(2, 2, "Deleted", "Old"),
                 show(3, 3, "No English", "Old"), show(4, 4, "Already", "English main"),
                 {"tvshowid": 5, "uniqueid": {"tvdb": "18071"}, "file": SOURCE + "Other/", "title": "Other"}]
        dirs = {path_key(SOURCE + name) for name in ("Soul Land", "No English", "Already", "Other")}
        plan, _ = plan_changes(shows, dirs, parse_titles(XML))
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["new"], NEW)


class Integration(unittest.TestCase):
    def test_preview_apply_rollback_and_conflict(self):
        state = show(1, 18071, "Soul Land", "Old")
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method, params = request["method"], request["params"]
                if method == "Files.GetDirectory":
                    result = {"files": [{"file": state["file"], "filetype": "directory"}]}
                elif method == "VideoLibrary.GetTVShows":
                    result = {"tvshows": [state]}
                elif method == "VideoLibrary.GetTVShowDetails":
                    result = {"tvshowdetails": state}
                elif method == "VideoLibrary.SetTVShowDetails":
                    calls.append(params)
                    state["title"] = params["title"]
                    result = "OK"
                else:
                    raise AssertionError(method)
                response = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                xml = tmp / "titles.xml"
                xml.write_bytes(XML)
                backup = tmp / "backup.json"
                base = [sys.executable, str(ROOT / "scripts/update_anidb_titles.py"),
                        "--url", f"http://127.0.0.1:{server.server_port}/jsonrpc"]
                plan = ["--source", SOURCE, "--titles-file", str(xml), "--aid", "18071"]

                def run(args, code=0):
                    p = subprocess.run(base + args, text=True, capture_output=True, check=False)
                    self.assertEqual(p.returncode, code, p.stdout + p.stderr)
                    return p

                preview = run(plan)
                self.assertIn(NEW, preview.stdout)
                self.assertIn("Files.GetDirectory", preview.stderr)
                self.assertIn("VideoLibrary.GetTVShows", preview.stderr)
                self.assertIn("Parsed 3 usable titles", preview.stderr)
                self.assertEqual(calls, [])
                applied = run(plan + ["--apply", "--backup", str(backup)])
                self.assertIn("1/1 AniDB 18071: writing title", applied.stderr)
                self.assertIn("1/1 AniDB 18071: verifying title", applied.stderr)
                self.assertEqual(calls, [{"tvshowid": 1, "title": NEW}])
                self.assertEqual(json.loads(backup.read_text())["changes"][0]["old"], "Old")
                run(["--restore", str(backup)])
                self.assertEqual(len(calls), 1)
                state["title"] = "Manual edit"
                run(["--restore", str(backup), "--apply"], code=1)
                self.assertEqual(state["title"], "Manual edit")
                state["title"] = NEW
                run(["--restore", str(backup), "--apply"])
                self.assertEqual(calls[-1], {"tvshowid": 1, "title": "Old"})
                self.assertEqual(state["playcount"], 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
