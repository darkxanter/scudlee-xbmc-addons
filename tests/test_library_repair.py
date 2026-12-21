"""Kodi library repair planning and RPC contract tests (no live media required)."""
import copy
import importlib.util
import json
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "script.library.repair"))
from library_repair import (build_plan, merge_history, PathProbe, transfer, remove_old,
                            RepairError, PRESENT, MISSING, UNKNOWN)
sys.path.pop(0)


def show(id_, path, uid="42"):
    return dict(tvshowid=id_, title="Anime", file=path, uniqueid={"anidb": uid})


def ep(id_, sid, path, number=1, uid="101", count=0, date="", position=0):
    return dict(episodeid=id_, tvshowid=sid, title=f"Episode {number}", file=path,
                season=1, episode=number, uniqueid={"anidb": uid} if uid else {},
                playcount=count, lastplayed=date,
                resume={"position": position, "total": 1200 if position else 0})


class FakeLibrary:
    def __init__(self, shows, episodes):
        self.shows = {s["tvshowid"]: copy.deepcopy(s) for s in shows}
        self.episodes = {e["episodeid"]: copy.deepcopy(e) for e in episodes}
        self.calls = []
        self.fail = None

    def snapshot(self):
        return copy.deepcopy(list(self.shows.values())), copy.deepcopy(list(self.episodes.values()))

    def rpc(self, method, **params):
        self.calls.append((method, params))
        if method == self.fail:
            return "FAILED"
        if method == "VideoLibrary.SetEpisodeDetails":
            fields = dict(params)
            self.episodes[fields.pop("episodeid")].update(fields)
        elif method == "VideoLibrary.RemoveEpisode":
            del self.episodes[params["episodeid"]]
        elif method == "VideoLibrary.RemoveTVShow":
            id_ = params["tvshowid"]
            self.shows.pop(id_)
            self.episodes = {i: e for i, e in self.episodes.items() if e["tvshowid"] != id_}
        else:
            raise AssertionError(method)
        return "OK"


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.shows = [show(1, "/anime/old/"), show(2, "/anime/new/")]
        self.old = ep(10, 1, "/anime/old/01.mkv", count=2, date="2026-01-01 10:00:00", position=240)
        self.new = ep(20, 2, "/anime/new/01.mkv")
        self.episodes = [self.old, self.new]
        self.status = {self.old["file"]: MISSING, self.new["file"]: PRESENT,
                       self.shows[0]["file"]: MISSING, self.shows[1]["file"]: PRESENT}
        self.probe = lambda path: self.status.get(path, UNKNOWN)

    def plan(self, **kwargs):
        return build_plan(self.shows, self.episodes, self.probe, **kwargs)

    def test_cross_show_transfer_then_delete(self):
        plan = self.plan()
        self.assertEqual(len(plan.operations), 1)
        self.assertEqual(plan.remove_shows, (1,))
        lib = FakeLibrary(self.shows, self.episodes)
        transfer(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertEqual(lib.episodes[20]["playcount"], 2)
        self.assertEqual(lib.episodes[20]["lastplayed"], self.old["lastplayed"])
        self.assertEqual(lib.episodes[20]["resume"], self.old["resume"])
        self.assertIn(10, lib.episodes)
        self.assertEqual(len(lib.calls), 1)
        remove_old(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertNotIn(1, lib.shows)
        self.assertEqual(set(lib.episodes), {20})

    def test_merged_show_keeps_show_and_removes_episode(self):
        self.new["tvshowid"] = 1
        self.shows = self.shows[:1]
        plan = self.plan()
        self.assertEqual(plan.remove_shows, ())
        lib = FakeLibrary(self.shows, self.episodes)
        transfer(plan, lib.snapshot, lib.rpc, self.probe)
        remove_old(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertEqual(set(lib.shows), {1})
        self.assertEqual(lib.calls[-1], ("VideoLibrary.RemoveEpisode", {"episodeid": 10}))

    def test_unmatched_old_episode_prevents_whole_show_removal(self):
        self.episodes.append(ep(11, 1, "/anime/old/02.mkv", 2, "102"))
        plan = self.plan()
        self.assertEqual(len(plan.operations), 1)
        self.assertEqual(plan.remove_shows, ())

    def test_unknown_source_and_multiple_destinations_skipped(self):
        self.status[self.old["file"]] = UNKNOWN
        self.assertFalse(self.plan().operations)
        self.status[self.old["file"]] = MISSING
        extra = ep(21, 2, "/anime/new/alternate/01.mkv")
        self.episodes.append(extra)
        self.status[extra["file"]] = PRESENT
        self.assertFalse(self.plan().operations)

    def test_both_present_skipped(self):
        self.status[self.old["file"]] = PRESENT
        self.assertFalse(self.plan().operations)

    def test_provider_conflict_skipped_even_with_same_number(self):
        self.new["uniqueid"] = {"anidb": "999"}
        self.assertFalse(self.plan().operations)
        self.new["uniqueid"] = {}
        self.assertTrue(self.plan().operations)
        self.shows[1]["uniqueid"] = {"anidb": "99"}
        self.assertFalse(self.plan().operations)

    def test_exact_episode_id_survives_changed_number(self):
        self.new["season"], self.new["episode"] = 2, 6
        self.assertTrue(self.plan().operations)

    def test_multi_episode_file_skipped(self):
        self.episodes.append(ep(21, 2, self.new["file"], 2, "102"))
        self.assertFalse(self.plan().operations)

    def test_merge_never_sums_counts_and_preserves_destination_resume(self):
        self.new.update(playcount=3, lastplayed="2026-02-01 10:00:00",
                        resume={"position": 30, "total": 1200})
        merged = merge_history(self.new, [self.old])
        self.assertEqual(merged, {"playcount": 3, "lastplayed": self.new["lastplayed"],
                                  "resume": self.new["resume"]})

    def test_newer_stale_completed_viewing_preserves_destination_resume(self):
        self.old["resume"] = {"position": 0, "total": 0}
        self.new.update(lastplayed="2025-12-01 10:00:00",
                        resume={"position": 300, "total": 1200})
        plan = self.plan()
        lib = FakeLibrary(self.shows, self.episodes)
        transfer(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertEqual(lib.episodes[20]["resume"], self.new["resume"])
        self.assertEqual(lib.episodes[20]["lastplayed"], self.old["lastplayed"])
        self.assertEqual(lib.episodes[20]["playcount"], 2)
        self.assertNotIn("resume", lib.calls[0][1])
        remove_old(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertEqual(lib.episodes[20]["resume"], self.new["resume"])

    def test_conflicting_bookmarks_preserve_destination_resume(self):
        self.new.update(lastplayed="2025-12-01 10:00:00",
                        resume={"position": 300, "total": 1200})
        self.assertEqual(merge_history(self.new, [self.old])["resume"], self.new["resume"])

    def test_newer_completed_viewing_does_not_restore_obsolete_resume(self):
        self.new.update(playcount=3, lastplayed="2026-02-01 10:00:00")
        self.assertEqual(merge_history(self.new, [self.old])["resume"]["position"], 0)

    def test_multiple_stale_records_merge_idempotently(self):
        other = ep(30, 1, "/anime/older/01.mkv", count=3)
        self.episodes.append(other)
        self.status[other["file"]] = MISSING
        plan = self.plan()
        self.assertEqual(len(plan.operations), 1)
        self.assertEqual(len(plan.operations[0].sources), 2)
        lib = FakeLibrary(self.shows, self.episodes)
        transfer(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertEqual(lib.episodes[20]["playcount"], 3)
        next_plan = build_plan(*lib.snapshot(), self.probe)
        lib.calls.clear()
        transfer(next_plan, lib.snapshot, lib.rpc, self.probe)
        self.assertEqual(lib.calls, [])

    def test_failed_write_cannot_remove(self):
        plan = self.plan()
        lib = FakeLibrary(self.shows, self.episodes)
        lib.fail = "VideoLibrary.SetEpisodeDetails"
        with self.assertRaises(RepairError):
            transfer(plan, lib.snapshot, lib.rpc, self.probe)
        with self.assertRaises(RepairError):
            remove_old(plan, lib.snapshot, lib.rpc, self.probe)
        self.assertIn(10, lib.episodes)

    def test_remove_rechecks_history_identity_availability(self):
        for change in ("new_history", "old_history", "path", "available", "new_episode"):
            with self.subTest(change=change):
                self.setUp()
                plan = self.plan()
                lib = FakeLibrary(self.shows, self.episodes)
                transfer(plan, lib.snapshot, lib.rpc, self.probe)
                if change == "new_history":
                    lib.episodes[20]["playcount"] = 0
                elif change == "old_history":
                    lib.episodes[10]["playcount"] = 5
                elif change == "path":
                    lib.episodes[20]["file"] = "/other.mkv"
                elif change == "available":
                    self.status[self.old["file"]] = PRESENT
                else:
                    lib.episodes[11] = ep(11, 1, "/anime/old/02.mkv", 2, "102")
                with self.assertRaises(RepairError):
                    remove_old(plan, lib.snapshot, lib.rpc, self.probe)
                self.assertIn(10, lib.episodes)
                self.assertFalse(any("Remove" in method for method, _ in lib.calls))

    def test_scope_by_selected_show(self):
        self.assertTrue(self.plan(selected_show=1).operations)
        self.assertTrue(self.plan(selected_show=2).operations)
        self.assertFalse(self.plan(selected_show=99).operations)


class AvailabilityTests(unittest.TestCase):
    def test_renamed_and_disconnected_paths(self):
        dirs = {"smb://server/share/anime/": (["new"], []),
                "smb://server/share/anime/new/": ([], ["01.mkv"]),
                "smb://server/offline/": ([], [])}
        def listdir(path):
            return dirs.get(path, ([], []))
        exists = lambda p: p == "smb://server/share/anime/new/01.mkv"
        probe = PathProbe(exists, listdir)
        self.assertEqual(probe("smb://server/share/anime/old/01.mkv"), MISSING)
        self.assertEqual(probe("smb://server/share/anime/new/01.mkv"), PRESENT)
        self.assertEqual(probe("smb://server/offline/anime/01.mkv"), UNKNOWN)
        self.assertEqual(probe("plugin://foo/bar"), UNKNOWN)

    def test_existing_but_unreadable_directory_is_unknown(self):
        dirs = {"/anime/": (["old", "new"], []), "/anime/old/": ([], [])}
        probe = PathProbe(lambda _: False, lambda p: dirs.get(p, ([], [])))
        self.assertEqual(probe("/anime/old/01.mkv"), UNKNOWN)


class DialogTests(unittest.TestCase):
    setUp = RepairTests.setUp
    def run_ui(self, answers, fail=False, context=False):
        lib = FakeLibrary(self.shows, self.episodes)
        calls, prompts = [], []
        if fail:
            lib.fail = "VideoLibrary.SetEpisodeDetails"
        def execute(payload):
            req = json.loads(payload)
            method, params = req["method"], req["params"]
            if method == "VideoLibrary.GetTVShows":
                items = list(lib.shows.values())
                result = {"tvshows": items, "limits": {"total": len(items)}}
            elif method == "VideoLibrary.GetEpisodes":
                items = list(lib.episodes.values())
                result = {"episodes": items, "limits": {"total": len(items)}}
            else:
                result = lib.rpc(method, **params)
            return json.dumps({"result": result})
        def yesno(*args):
            prompts.append((args, lib.episodes[20]["playcount"]))
            return next(answers)
        dialog = SimpleNamespace(select=lambda *_: 0, textviewer=lambda *a: calls.append(a),
                                 ok=lambda *a: calls.append(a), yesno=yesno)
        progress = SimpleNamespace(create=lambda *_: None, update=lambda *_: None,
                                   close=lambda: None, iscanceled=lambda: False)
        addon = SimpleNamespace(getLocalizedString=lambda id_: str(id_))
        modules = {"xbmc": SimpleNamespace(executeJSONRPC=execute, executebuiltin=lambda *_: None),
                   "xbmcaddon": SimpleNamespace(Addon=lambda *_: addon),
                   "xbmcgui": SimpleNamespace(Dialog=lambda: dialog, DialogProgress=lambda: progress),
                   "xbmcvfs": SimpleNamespace(exists=lambda p: p == self.new["file"],
                                              listdir=lambda p: (["new"], []) if p == "/anime/" else ([], []))}
        script = Path(__file__).resolve().parents[1] / "script.library.repair" / "default.py"
        spec = importlib.util.spec_from_file_location("repair_ui", script)
        ui = importlib.util.module_from_spec(spec)
        item = SimpleNamespace(getVideoInfoTag=lambda: SimpleNamespace(getDbId=lambda: 2,
                                                                       getMediaType=lambda: "tvshow"))
        with patch.dict(sys.modules, modules), patch.object(sys, "listitem", item if context else None, create=True):
            spec.loader.exec_module(ui)
            if fail:
                with self.assertRaises(RepairError):
                    ui.run()
            else:
                ui.run()
        return lib, prompts

    def test_decline_transfer_no_mutation(self):
        lib, prompts = self.run_ui(iter([False]))
        self.assertEqual(lib.calls, [])
        self.assertEqual(len(prompts), 1)

    def test_decline_removal_preserves_old_records(self):
        lib, prompts = self.run_ui(iter([True, False]))
        self.assertIn(10, lib.episodes)
        self.assertEqual(lib.episodes[20]["playcount"], 2)
        self.assertEqual([count for _, count in prompts], [0, 2])

    def test_decline_removal_does_not_lose_destination_bookmark(self):
        self.old["resume"] = {"position": 0, "total": 0}
        self.new.update(lastplayed="2025-12-01 10:00:00",
                        resume={"position": 300, "total": 1200})
        lib, prompts = self.run_ui(iter([True, False]))
        self.assertEqual(len(prompts), 2)
        self.assertIn(10, lib.episodes)
        self.assertEqual(lib.episodes[20]["resume"], self.new["resume"])
        self.assertNotIn("resume", lib.calls[0][1])

    def test_confirm_removal_after_verified_history(self):
        lib, prompts = self.run_ui(iter([True, True]), context=True)
        self.assertEqual([count for _, count in prompts], [0, 2])
        self.assertNotIn(10, lib.episodes)

    def test_transfer_failure_never_offers_removal(self):
        lib, prompts = self.run_ui(iter([True]), fail=True)
        self.assertEqual(len(prompts), 1)
        self.assertIn(10, lib.episodes)
        self.assertFalse(any("Remove" in method for method, _ in lib.calls))


if __name__ == "__main__":
    unittest.main()
