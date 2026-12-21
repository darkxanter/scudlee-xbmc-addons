"""Plan and apply Kodi episode history repair using only library JSON-RPC."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isclose
import re
from urllib.parse import unquote, urlsplit

PRESENT, MISSING, UNKNOWN = "present", "missing", "unknown"
SHOW_FIELDS = ["title", "file", "uniqueid"]
EPISODE_FIELDS = ["title", "file", "tvshowid", "season", "episode", "uniqueid",
                  "playcount", "lastplayed", "resume"]
PROVIDERS = {"anidb", "tmdb", "tvdb", "imdb"}


class RepairError(RuntimeError):
    pass


def path_key(path):
    # Conservative comparison: avoid treating case/encoding variants as separate files.
    return unquote(path or "").replace("\\", "/").rstrip("/").casefold()


def path_parts(path):
    """Return (volume root, relative components) for ordinary Kodi paths."""
    if not path or "|" in path:
        return None
    if re.match(r"^[A-Za-z]:[/\\]", path):
        return path[:3].replace("\\", "/"), path[3:].replace("\\", "/").strip("/").split("/")
    if path.startswith("/") and not path.startswith("//"):
        return "/", path.strip("/").split("/")
    try:
        parts = urlsplit(path)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("smb", "nfs") or not parts.netloc or parts.query or parts.fragment:
        return None
    components = parts.path.strip("/").split("/")
    if len(components) < 2:
        return None  # Never infer that a share/export itself is missing.
    return f"{parts.scheme}://{parts.netloc}/{components[0]}/", components[1:]


class PathProbe:
    """A missing file requires positive evidence from a readable ancestor.

    Empty/inaccessible listings are unknown, not missing. Never walk above
    the network share, and never use virtual/stacked/plugin paths.
    """
    def __init__(self, exists, listdir):
        self.exists = exists
        self.listdir = listdir
        self.reset()

    def reset(self):
        self._listings = {}
        self._status = {}

    def __call__(self, path):
        if path not in self._status:
            self._status[path] = self._probe(path)
        return self._status[path]

    def _probe(self, path):
        parsed = path_parts(path)
        if not parsed:
            return UNKNOWN
        root, components = parsed
        if any(unquote(c) in ("", ".", "..") for c in components):
            return UNKNOWN
        try:
            if self.exists(path):
                return PRESENT
            # Work from the nearest parent outward: a user may have access
            # to a media folder but not to listings higher in the share.
            for index in range(len(components) - 1, -1, -1):
                current = root + ("/".join(components[:index]) + "/" if index else "")
                if current not in self._listings:
                    try:
                        self._listings[current] = self.listdir(current)
                    except (OSError, RuntimeError):
                        self._listings[current] = ([], [])
                directories, files = self._listings[current]
                if not directories and not files:
                    continue
                key = path_key(components[index])
                matches = [entry for entry in (*directories, *files) if path_key(entry) == key]
                if not matches:
                    return UNKNOWN if root == "/" and current == root else MISSING
                # An existing component, but listing/exists below it failed.
                # This could be a permissions problem or an offline mount.
                return UNKNOWN
        except (OSError, RuntimeError, ValueError):
            return UNKNOWN
        return UNKNOWN


def identifiers(item):
    result = {}
    for key, value in (item.get("uniqueid") or {}).items():
        key, value = key.lower(), str(value).strip().lower()
        if key in PROVIDERS and re.fullmatch(r"(?:tt)?[0-9]+", value) and value not in ("0", "tt0"):
            result[key] = value
    return result


def compare_ids(left, right):
    a, b = identifiers(left), identifiers(right)
    common = a.keys() & b.keys()
    if any(a[k] != b[k] for k in common):
        return -1
    return 1 if common else 0


def episode_number(ep):
    season, episode = ep.get("season"), ep.get("episode")
    if isinstance(season, int) and isinstance(episode, int) and season >= 0 and episode >= 0:
        return season, episode
    return None


def history(ep):
    resume = ep.get("resume") or {}
    position = float(resume.get("position") or 0)
    total = float(resume.get("total") or 0)
    return {"playcount": int(ep.get("playcount") or 0),
            "lastplayed": ep.get("lastplayed") or "",
            "resume": {"position": position, "total": total if position else 0}}


def merge_history(target, sources):
    states = [history(e) for e in [target, *sources]]
    # Counts can represent the same historical viewings: never sum them.
    latest = max(s["lastplayed"] for s in states)
    # The current file's bookmark is authoritative. A last-played date is
    # not evidence that a missing bookmark on an obsolete file clears it.
    resume = states[0]["resume"]
    if resume["position"] <= 0:
        # Restore a missing bookmark only from the latest activity, not
        # an older bookmark superseded by a later completed viewing.
        recent = [s for s in states if s["lastplayed"] == latest]
        resume = next((s["resume"] for s in recent if s["resume"]["position"] > 0),
                      resume)
    return {"playcount": max(s["playcount"] for s in states),
            "lastplayed": latest, "resume": resume}


def history_matches(actual, expected, allow_generated_date=False):
    current = history(actual)
    return (current["playcount"] == expected["playcount"]
            and (current["lastplayed"] == expected["lastplayed"]
                 or allow_generated_date and not expected["lastplayed"])
            and all(isclose(current["resume"][k], expected["resume"][k], rel_tol=0, abs_tol=0.1)
                    for k in ("position", "total")))


def identity(item, kind):
    fields = ("tvshowid", "file", "uniqueid") if kind == "show" else (
        "episodeid", "tvshowid", "file", "uniqueid", "season", "episode")
    return tuple(item.get(field) for field in fields)


@dataclass(frozen=True)
class Operation:
    target: dict
    sources: tuple
    expected: dict


@dataclass(frozen=True)
class Plan:
    operations: tuple
    shows: tuple
    remove_shows: tuple


def build_plan(shows, episodes, probe, selected_show=None, progress=lambda *_: None):
    by_show = {s["tvshowid"]: s for s in shows}
    show_index = defaultdict(set)
    episode_index = defaultdict(set)
    number_index = defaultdict(set)
    all_episodes = {ep["episodeid"]: ep for ep in episodes}
    files = Counter(path_key(ep.get("file")) for ep in episodes)
    for s in shows:
        for provider in identifiers(s).items():
            show_index[provider].add(s["tvshowid"])
    for ep in episodes:
        sid, eid = ep["tvshowid"], ep["episodeid"]
        for provider in identifiers(ep).items():
            episode_index[(sid, provider)].add(eid)
        number = episode_number(ep)
        if number is not None:
            number_index[(sid, number)].add(eid)

    grouped = defaultdict(list)
    for i, old in enumerate(episodes):
        progress(i, len(episodes))
        sid, eid = old["tvshowid"], old["episodeid"]
        show = by_show.get(sid)
        if not show or not old.get("file") or files[path_key(old["file"])] != 1:
            continue
        related = {sid}
        for provider in identifiers(show).items():
            related.update(show_index[provider])
        related = {s for s in related if s == sid or compare_ids(show, by_show[s]) == 1}
        if selected_show is not None and selected_show not in related:
            continue

        exact, numbered = set(), set()
        for s in related:
            for provider in identifiers(old).items():
                exact.update(episode_index[(s, provider)])
            number = episode_number(old)
            if number is not None:
                numbered.update(number_index[(s, number)])
        exact.discard(eid)
        numbered.discard(eid)
        exact = {e for e in exact if compare_ids(old, all_episodes[e]) == 1}
        numbered = {e for e in numbered if compare_ids(old, all_episodes[e]) >= 0}
        candidates = exact or numbered
        if not candidates or probe(old["file"]) != MISSING:
            continue
        # Only one existing counterpart, not an unidentified or ambiguous file.
        live = []
        for candidate in candidates:
            new = all_episodes[candidate]
            if not new.get("file"):
                continue
            if probe(new["file"]) == PRESENT:
                live.append(new)
        if len(live) != 1:
            continue
        new = live[0]
        if files[path_key(new["file"])] != 1:
            continue
        if selected_show is not None and selected_show not in (sid, new["tvshowid"]):
            continue
        grouped[new["episodeid"]].append(old)

    operations = tuple(Operation(all_episodes[eid], tuple(sorted(sources, key=lambda e: e["episodeid"])),
                                 merge_history(all_episodes[eid], sources))
                       for eid, sources in sorted(grouped.items()))
    involved = {e["tvshowid"] for op in operations for e in (op.target, *op.sources)}
    # Delete an entire show only if every episode is mapped to a single *other*
    # show and the old directory is positively missing.
    destinations = defaultdict(set)
    old_ids = defaultdict(set)
    all_ids = defaultdict(set)
    for ep in episodes:
        all_ids[ep["tvshowid"]].add(ep["episodeid"])
    for op in operations:
        for old in op.sources:
            old_ids[old["tvshowid"]].add(old["episodeid"])
            destinations[old["tvshowid"]].add(op.target["tvshowid"])
    remove_shows = tuple(sorted(sid for sid, ids in old_ids.items()
                                if ids == all_ids[sid] and len(destinations[sid]) == 1
                                and sid not in destinations[sid]
                                and probe(by_show[sid].get("file", "")) == MISSING))
    return Plan(operations, tuple(by_show[sid] for sid in sorted(involved)), remove_shows)


def validate(plan, snapshot, probe, transferred):
    if hasattr(probe, "reset"):
        probe.reset()
    shows, episodes = snapshot()
    show_by_id = {s["tvshowid"]: s for s in shows}
    ep_by_id = {e["episodeid"]: e for e in episodes}
    files = Counter(path_key(e.get("file")) for e in episodes)
    for show in plan.shows:
        current = show_by_id.get(show["tvshowid"])
        if current is None or identity(current, "show") != identity(show, "show"):
            raise RepairError("TV show changed; scan again")
    for op in plan.operations:
        for ep in (op.target, *op.sources):
            current = ep_by_id.get(ep["episodeid"])
            if (current is None or identity(current, "episode") != identity(ep, "episode")
                    or files[path_key(ep["file"])] != 1):
                raise RepairError("Episode identity or file changed; scan again")
            target = ep is op.target
            expected = op.expected if target and transferred else history(ep)
            if not history_matches(current, expected, target and transferred):
                raise RepairError("Playback history changed or was not confirmed; scan again")
            if probe(ep["file"]) != (PRESENT if target else MISSING):
                raise RepairError("File availability changed; scan again")
    for sid in plan.remove_shows:
        expected = {ep["episodeid"] for op in plan.operations for ep in op.sources if ep["tvshowid"] == sid}
        actual = {ep["episodeid"] for ep in episodes if ep["tvshowid"] == sid}
        if actual != expected or probe(show_by_id[sid]["file"]) != MISSING:
            raise RepairError("Old show changed; scan again")


def transfer(plan, snapshot, rpc, probe, progress=lambda *_: None):
    validate(plan, snapshot, probe, transferred=False)
    for i, op in enumerate(plan.operations):
        progress(i, len(plan.operations))
        before = history(op.target)
        changes = {k: v for k, v in op.expected.items() if before[k] != v}
        if "resume" in changes and (before["resume"]["position"] > 0
                                    or changes["resume"]["position"] <= 0):
            raise RepairError("Refusing to clear or overwrite an existing resume point")
        if changes:
            # Kodi fills an unspecified lastplayed timestamp for a watched file.
            if changes.get("lastplayed") == "":
                changes.pop("lastplayed")
            if rpc("VideoLibrary.SetEpisodeDetails", episodeid=op.target["episodeid"], **changes) != "OK":
                raise RepairError("Kodi refused the history update")
    validate(plan, snapshot, probe, transferred=True)


def remove_old(plan, snapshot, rpc, probe):
    # Called only after a separate user confirmation; all transfers must still
    # be confirmed before the first removal. No file deletion or CleanLibrary.
    validate(plan, snapshot, probe, transferred=True)
    for sid in plan.remove_shows:
        if rpc("VideoLibrary.RemoveTVShow", tvshowid=sid) != "OK":
            raise RepairError("Kodi refused to remove the old show")
    old_ids = set()
    for op in plan.operations:
        for ep in op.sources:
            old_ids.add(ep["episodeid"])
            if ep["tvshowid"] not in plan.remove_shows:
                if rpc("VideoLibrary.RemoveEpisode", episodeid=ep["episodeid"]) != "OK":
                    raise RepairError("Kodi refused to remove the old episode")
    shows, episodes = snapshot()
    if (old_ids.intersection(e["episodeid"] for e in episodes)
            or set(plan.remove_shows).intersection(s["tvshowid"] for s in shows)):
        raise RepairError("Kodi did not confirm removal of all old entries")
    current = {e["episodeid"]: e for e in episodes}
    for op in plan.operations:
        ep = current.get(op.target["episodeid"])
        if (ep is None or identity(ep, "episode") != identity(op.target, "episode")
                or not history_matches(ep, op.expected, True)):
            raise RepairError("Could not confirm destination after removal")
