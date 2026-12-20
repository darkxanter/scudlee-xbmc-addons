"""Manual Kodi program/context-menu entry point for Library Repair."""
import json
import re
import sys

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from library_repair import (EPISODE_FIELDS, SHOW_FIELDS, PathProbe, RepairError,
                            build_plan, history, remove_old, transfer)

ADDON = xbmcaddon.Addon("script.library.repair")


def tr(id_):
    return ADDON.getLocalizedString(id_)


def rpc(method, **params):
    response = json.loads(xbmc.executeJSONRPC(json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})))
    if "error" in response or "result" not in response:
        raise RepairError(f"{method}: {response.get('error', 'missing result')}")
    return response["result"]


def get_collection(method, key, fields):
    # Request the full library and reject truncated responses before acting.
    result = rpc(method, properties=fields)
    items = result.get(key, [])
    id_field = "tvshowid" if key == "tvshows" else "episodeid"
    if (len(items) != result["limits"]["total"]
            or len({item[id_field] for item in items}) != len(items)):
        raise RepairError("Incomplete or ambiguous Kodi library response")
    return items


def snapshot():
    return (get_collection("VideoLibrary.GetTVShows", "tvshows", SHOW_FIELDS),
            get_collection("VideoLibrary.GetEpisodes", "episodes", EPISODE_FIELDS))


def display_path(path):
    # Do not expose credentials from embedded SMB URLs in the preview.
    return re.sub(r"(://)[^/]*@", r"\1***@", path)


def plan_report(plan):
    names = {s["tvshowid"]: s["title"] for s in plan.shows}
    lines = [tr(32005).format(count=sum(len(op.sources) for op in plan.operations),
                              targets=len(plan.operations), shows=len(plan.remove_shows)),
             "", tr(32006)]
    for op in plan.operations:
        target = op.target
        lines.extend(["", f'{names[target["tvshowid"]]} — S{target["season"]:02}E{target["episode"]:02}',
                      f'+ {display_path(target["file"])}',
                      tr(32007).format(before=history(target)["playcount"],
                                       after=op.expected["playcount"],
                                       date=op.expected["lastplayed"] or "—",
                                       resume=int(op.expected["resume"]["position"]))])
        for old in op.sources:
            lines.append(f'- {display_path(old["file"])}')
    if plan.remove_shows:
        lines.extend(["", tr(32008)])
        for s in plan.shows:
            if s["tvshowid"] in plan.remove_shows:
                lines.append(f'- {s["title"]}: {display_path(s["file"])}')
    return "\n".join(lines)


class Cancelled(Exception):
    pass


def run():
    dialog = xbmcgui.Dialog()
    probe = PathProbe(xbmcvfs.exists, xbmcvfs.listdir)
    header = tr(32000)
    shows, episodes = snapshot()
    selected = None
    item = getattr(sys, "listitem", None)
    if item is not None:
        tag = item.getVideoInfoTag()
        dbid = tag.getDbId()
        if tag.getMediaType() == "tvshow" and any(s["tvshowid"] == dbid for s in shows):
            selected = dbid
        elif tag.getMediaType() == "episode":
            selected = next((e["tvshowid"] for e in episodes if e["episodeid"] == dbid), None)
        if selected is None:
            dialog.ok(header, tr(32002))
            return
    else:
        ordered = sorted(shows, key=lambda s: (s["title"].casefold(), s["file"]))
        options = [tr(32001)] + [f'{s["title"]} — {display_path(s["file"])}' for s in ordered]
        choice = dialog.select(header, options)
        if choice < 0:
            return
        if choice > 0:
            selected = ordered[choice - 1]["tvshowid"]

    progress = xbmcgui.DialogProgress()
    progress.create(header, tr(32003))

    def scan_progress(i, total):
        if progress.iscanceled():
            raise Cancelled()
        if i % 20 == 0:
            progress.update(int(100 * i / max(1, total)), tr(32003))

    try:
        plan = build_plan(shows, episodes, probe, selected_show=selected, progress=scan_progress)
    except Cancelled:
        return
    finally:
        progress.close()
    if not plan.operations:
        dialog.ok(header, tr(32004))
        return

    dialog.textviewer(header, plan_report(plan))
    if not dialog.yesno(header, tr(32009)):
        return

    progress = xbmcgui.DialogProgress()
    progress.create(header, tr(32010))

    def transfer_progress(i, total):
        if progress.iscanceled():
            raise Cancelled()
        progress.update(int(100 * i / max(1, total)), tr(32010))

    try:
        transfer(plan, snapshot, rpc, probe, progress=transfer_progress)
    except Cancelled:
        dialog.ok(header, tr(32011))
        return
    finally:
        progress.close()

    # Always ask separately, after read-back of the copied history.
    if not dialog.yesno(header, tr(32012).format(
            count=sum(len(op.sources) for op in plan.operations), shows=len(plan.remove_shows))):
        xbmc.executebuiltin("Container.Refresh")
        dialog.ok(header, tr(32013))
        return

    remove_old(plan, snapshot, rpc, probe)
    xbmc.executebuiltin("Container.Refresh")
    dialog.ok(header, tr(32014))


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        # Avoid logging file paths/credentials from API errors.
        xbmcgui.Dialog().ok(tr(32000), tr(32015).format(error=display_path(str(error))))
