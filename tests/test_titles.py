"""Regression checks for XML title selection and release packaging.

These tests exercise scraper regexes with Kodi's destination replacement rules,
not the Kodi runtime or live AniDB API.
"""
import hashlib
import re
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
COMMON = "metadata.common.anidb.net"
TV = "metadata.tvshows.anidb.net.mod"
SCRAPER = ET.parse(ROOT / COMMON / "anidb.xml").getroot()

def title_for(xml, official=True, language="en", override=""):
    result = ""
    for rule in SCRAPER.find("ParseTitle/RegExp").findall("RegExp"):
        if rule.get("input") not in ("$$1", "$$18"):
            continue
        if rule.get("conditional") == "OfficialName" and not official:
            continue
        expr = rule.find("expression")
        if expr.get("clear") == "yes":
            result = ""
        pattern = expr.text.replace("$INFO[OfficialLanguage]", language)
        match = re.search(pattern, xml if rule.get("input") == "$$1" else override)
        if match:
            result = match.expand(rule.get("output"))
    return ET.fromstring(result).text if result else None

MAIN = '<title type="main" xml:lang="x-zht">Douluo Dalu II: Jueshi Tangmen</title>'
EN = "Soul Land 2: The Peerless Tang Clan"
SYN = '<title xml:lang="en" type="synonym">Soul Land II</title>'

class Titles(unittest.TestCase):
    def test_official_both_attribute_orders(self):
        for attributes in ('type="official" xml:lang="en"', 'xml:lang="en" type="official"', 'xml:lang="en" extra="value" type="official"'):
            official = f"<title {attributes}>{EN}</title>"
            for xml in (MAIN + SYN + official, official + MAIN + SYN):
                self.assertEqual(title_for(xml), EN)

    def test_synonyms(self):
        self.assertEqual(title_for(MAIN + SYN), "Soul Land II")
        self.assertEqual(title_for(MAIN + SYN.replace("synonym", "syn")), "Soul Land II")
        empty = '<title type="official" xml:lang="en">  </title>'
        self.assertEqual(title_for(MAIN + SYN + empty), "Soul Land II")

    def test_fallback_and_disable(self):
        self.assertEqual(title_for(MAIN + SYN, language="ru"), "Douluo Dalu II: Jueshi Tangmen")
        self.assertEqual(title_for(MAIN + SYN, official=False), "Douluo Dalu II: Jueshi Tangmen")
        self.assertEqual(title_for(MAIN + SYN, override="<title>Custom</title>"), "Custom")

    def test_language_not_romanization(self):
        foreign = '<title type="synonym" xml:lang="x-jat">Romanized</title>'
        self.assertEqual(title_for(MAIN + foreign + SYN), "Soul Land II")

    def test_search_aliases(self):
        xml = '<anime aid="18071">' + MAIN + SYN.replace("synonym", "syn") + '</anime>'
        rules = SCRAPER.find("GetSearchResults/RegExp").findall("RegExp")[1].findall("RegExp")
        alias = next(r.find("expression").text for r in rules if r.get("conditional") == "OfficialName" and "(?:syn|synonym)" in r.find("expression").text)
        pattern = alias.replace("$INFO[OfficialLanguage]", "en").replace("$$6", "Soul[^<]*Land[^<]*")
        self.assertEqual(re.search(pattern, xml).group(1), "18071")

class Release(unittest.TestCase):
    def test_manifests_and_zips(self):
        index = ET.parse(ROOT / "addons.xml").getroot()
        self.assertEqual(hashlib.md5((ROOT / "addons.xml").read_bytes()).hexdigest(), (ROOT / "addons.xml.md5").read_text())
        for name in (COMMON, TV):
            manifest = ET.parse(ROOT / name / "addon.xml").getroot()
            version = manifest.attrib["version"]
            self.assertEqual(index.find(f"addon[@id='{name}']").attrib["version"], version)
            if name == TV:
                required = manifest.find(f"requires/import[@addon='{COMMON}']").attrib["version"]
                available = index.find(f"addon[@id='{COMMON}']").attrib["version"]
                self.assertLessEqual(tuple(map(int, required.split("."))), tuple(map(int, available.split("."))))
            archive = ROOT / "repo" / name / f"{name}-{version}.zip"
            with zipfile.ZipFile(archive) as z:
                self.assertIsNone(z.testzip())
                files = [p for p in (ROOT / name).rglob("*") if p.is_file()
                         and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")
                         and not any(part.startswith(".") for part in p.relative_to(ROOT / name).parts)]
                self.assertEqual(set(z.namelist()), {p.relative_to(ROOT).as_posix() for p in files})
                for p in files:
                    self.assertEqual(z.read(p.relative_to(ROOT).as_posix()), p.read_bytes())

    def test_settings_labels(self):
        settings = ET.parse(ROOT / TV / "resources/settings.xml").getroot()
        po = (ROOT / TV / "resources/language/resource.language.en_gb/strings.po").read_text()
        ids = {int(m) for m in re.findall(r'msgctxt "#(\d+)"', po)}
        for setting in settings.iter("setting"):
            labels = [setting.get("label", "")] + setting.get("lvalues", "").split("|")
            for label in labels:
                if label.isdigit():
                    self.assertIn(int(label), ids)

if __name__ == "__main__":
    unittest.main()
