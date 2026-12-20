"""Pure Python metadata conversion. AniDB IDs and local numbering stay unchanged."""
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from urllib.parse import urlparse, parse_qs
from xml.etree import ElementTree as ET

from title_options import XML_LANG
from anidb_client import API

PIC = "https://cdn.anidb.net/images/main/"


def val(node, path, default=""):
    return (node.findtext(path) or default).strip()


def integer(value, default=0):
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def unique(values):
    return list(dict.fromkeys(v for v in values if v))


def names(node):
    return [(t.text.strip(), t.get(XML_LANG, ""), t.get("type", ""))
            for t in ([] if node is None else node.findall("title")) if t.text and t.text.strip()]


def title_pair(node, settings):
    titles = names(node)
    def get(lang, types):
        return next((n for kind in types for n, l, k in titles if l == lang and k == kind), "")
    main = next((n for n, _, k in titles if k == "main"), titles[0][0] if titles else "")
    lang = settings["OfficialLanguage"]
    translated = get(lang, ("official", "synonym", "syn"))
    return (translated or main, get(lang, ("official",))) if settings["OfficialName"] else (main, get("en", ("official",)))


def supplemental_title(title, supplements):
    """Apply the same title mapping for scraping and a title-only reset."""
    for supp in supplements:
        value = val(supp, "title")
        if value and (supp.get("replace") in ("true", "yes") or not title):
            title = value
    return title


def aid_from(value):
    value = str(value or "").strip()
    if re.fullmatch(r"\d{1,12}", value):
        return value
    match = re.search(r"(?:https?://(?:www\.)?anidb\.net/(?:anime/|a)|(?:[?&]|&amp;|^|\b)aid=)(\d+)(?!\d)", value, re.I)
    return match.group(1) if match else None


def normalize(value):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold()))


def find_titles(root, query, year, settings, allowed=None):
    q = normalize(query)
    if not q and allowed is None:
        return []
    results = []
    for anime in root.findall("anime"):
        aid = anime.get("aid")
        if not aid or (allowed is not None and aid not in allowed):
            continue
        title, _ = title_pair(anime, settings)
        aliases = [normalize(n) for n, _, _ in names(anime)]
        scores = [1.0 if q == a else .95 if q and q in a else
                  SequenceMatcher(None, q, a).ratio() if q and set(q.split()).intersection(a.split()) else 0 for a in aliases]
        score = max(scores, default=0)
        if allowed is not None or score >= .62:
            if year and title.endswith("(" + str(year) + ")"):
                score = min(1, score + .05)
            results.append((aid, title, score))
    return sorted(results, key=lambda x: -x[2])[:100]


def ep_number(ep):
    value = val(ep, "epno").lower()
    if value.isdigit():
        return 1, int(value)
    m = re.fullmatch(r"([sctpo])(\d+)", value)
    if not m or m[1] != "s" and int(m[2]) > 99:
        return None
    return 0, {"s": 0, "c": 100, "t": 200, "p": 300, "o": 400}[m[1]] + int(m[2])


def ep_title(ep, lang):
    titles = names(ep)
    return next((n for l in unique([lang, "en"]) for n, x, _ in titles if l == x),
                titles[0][0] if titles else "Episode " + val(ep, "epno"))


def episode_guide(aid):
    # Keep the old guide URL so existing library records do not need rewriting.
    return '<episodeguide><url gzip="yes" cache="%s.xml">%s</url></episodeguide>' % (aid, API.replace("&", "&amp;") + aid)


def episode_url(aid, eid):
    return API + aid + "&episodeid=" + eid


def episode_ids(url):
    aid = aid_from(url)
    eid = parse_qs(urlparse(url).query).get("episodeid", [""])[0]
    if not aid or not re.fullmatch(r"\d+", eid):
        raise ValueError("Invalid episode URL")
    return aid, eid


def mapped_numbers(mapping, season, number):
    rules = [m for m in mapping.findall("mapping-list/mapping") if m.get("anidbseason") == str(season)]
    for rule in rules:
        pairs = dict(re.findall(r"(?:^|;)(\d+)-([^;]+)", rule.text or ""))
        if str(number) in pairs:
            return rule.get("tvdbseason", str(season)), [int(n) for n in pairs[str(number)].split("+") if n.isdigit()]
    for rule in rules:
        if integer(rule.get("start"), -1) <= number <= integer(rule.get("end"), -1):
            return rule.get("tvdbseason", str(season)), [number + integer(rule.get("offset"))]
    target = mapping.get("defaulttvdbseason", str(season)) if season == 1 else str(season)
    return target, [number + (integer(mapping.get("episodeoffset")) if season == 1 else 0)]


def reverse_number(mapping, season, number):
    for ep in mapping.findall("mapping-list/mapping"):
        if ep.get("tvdbseason") != str(season):
            continue
        for src, dest in re.findall(r"(?:^|;)(\d+)-([^;]+)", ep.text or ""):
            if str(number) in dest.split("+"):
                return ep.get("anidbseason"), int(src)
        n = number - integer(ep.get("offset"))
        if integer(ep.get("start"), -1) <= n <= integer(ep.get("end"), -1):
            return ep.get("anidbseason"), n
    if mapping.get("defaulttvdbseason") == str(season):
        return "1", number - integer(mapping.get("episodeoffset"))
    return None, number


def cap(s):
    return " ".join(x[:1].upper() + x[1:] for x in s.split())


def children(anime):
    tree = defaultdict(list)
    for tag in anime.findall("tags/tag"):
        tree[tag.get("parentid")].append(tag)
    return tree


def walk(tree, root, depth=1, seen=frozenset()):
    if root in seen:
        return
    for tag in tree[root]:
        yield tag, depth
        yield from walk(tree, tag.get("id"), depth+1, seen | {root})


def genres(anime, settings):
    tree = children(anime)
    adult = integer(settings["AdultGenres"], 1)
    hentai = any(t.get("id") == "2615" for t in anime.findall("tags/tag"))
    candidates = [(t,d) for r in ("2611","2607") for t,d in walk(tree,r)
                  if integer(t.get("weight")) >= integer(settings["MinGenreWeight2"])
                  and t.get("localspoiler") == "false"]
    forbidden = {t.get("id") for t,_ in walk(tree,"2848")} if not (adult == 2 or adult == 1 and hentai) else set()
    ids = {t.get("id") for t,_ in candidates}
    skip = set("2651 2654 5850 2910 760 2879".split()) | forbidden
    parents = set("2653 2094 2879".split()) | (ids & {"2636","2856"})
    skip |= {t.get("parentid") for t,_ in candidates if t.get("parentid") in "2202 2274 2881 2756 6191 2883 2794 2869 2885 36".split()}
    skip |= {t.get("id") for t,_ in candidates if t.get("parentid")=="2858" and t.get("id") not in ("2782","2783")}
    for triggers, suppressed in [(("2647","2648","2649"),"2849"),(("2282",),"2572"),(("2623","2503"),"2094"),(("2503",),"2623"),(("2645",),"2644"),(("5929",),"2639")]:
        if ids.intersection(triggers): skip.add(suppressed)
    candidates.sort(key=lambda x: (-integer(x[0].get("weight")), x[1], x[0].get("update","")))
    return unique(cap(val(t,"name")) for t,_ in candidates if t.get("id") not in skip and t.get("parentid") not in parents)[:integer(settings["GenreCount2"])]


def tags(anime, settings):
    if not settings["UseTags"]:
        return []
    result = settings["TagList"].split(";") if settings["AddTagsToAll"] else []
    tree = children(anime)
    for flag, root, prefix, precise in (("SourceTags","2609","SourcePrefix",True),
            ("LocationTags","2613","LocationPrefix",settings["PreciseLocation"]),
            ("AudienceTags","2606","AudiencePrefix",True)):
        if settings[flag]:
            result.extend(settings[prefix]+cap(val(t,"name")) for t,_ in walk(tree,root)
                          if not precise or not tree[t.get("id")])
    return unique(x.strip() for x in result)


def plot(anime, keep_source):
    text = val(anime, "description")
    text = re.sub(r"https?://anidb\.net/\S+\s+\[([^]]+)\]", r"\1", text)
    text = re.sub(r"\[url=[^]]+\](.*?)\[/url\]", r"\1", text, flags=re.S|re.I)
    text = re.sub(r"\[/?[biu]\]", "", text)
    lines = text.splitlines()
    source = []
    # AniDB descriptions conventionally start with "* Based on ...".
    while lines and lines[0].lstrip().startswith("*"):
        source.append(lines.pop(0).lstrip().lstrip("*").strip())
    clean = []
    for line in lines:
        stripped = line.strip()
        if re.match(r"(?i)^(?:[*—~-]\s*)?(?:source|description by|written by|note)\s*:", stripped):
            if stripped.lower().lstrip("* ").startswith("source"):
                source.append(stripped.lstrip("* "))
            continue
        if re.match(r"(?i)^https?://\S+$", stripped):
            continue
        clean.append(line)
    result = "\n".join(clean).strip()
    if keep_source and source:
        result = (result + "\n\n" + "\n".join(source)).strip()
    return result



def creators(anime):
    data = anime.findall("creators/name")
    return (unique(n.text for n in data if re.match(r"Original|Character",n.get("type",""))),
            unique(n.text for n in data if n.get("type")=="Direction"),
            unique(n.text for n in data if n.get("type")=="Animation Work"),
            unique(n.text for n in data if n.get("type")=="Work"))


def cast(anime, settings, eid=None):
    result = []
    for ch in anime.findall("characters/character"):
        kind = ch.get("type")
        allowed = kind == "main character in" or kind == "secondary cast in" and settings["SecondAsMain"] or kind == "appears in" and settings["AppearsInAsMain"]
        if eid:
            allowed = kind == "appears in" or kind == "secondary cast in" and not settings["SecondAsMain"]
            allowed = allowed and eid in re.findall(r"\d+", val(ch,"episodes"))
        if allowed:
            for actor in ch.findall("seiyuu"):
                if actor.text:
                    result.append((actor.text, val(ch,"name"), PIC + actor.get("picture") if actor.get("picture") else ""))
    return unique(result)
