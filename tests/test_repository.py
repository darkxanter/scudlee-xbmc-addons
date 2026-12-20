"""Verify the generated Kodi repository and a simulated release."""
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
from urllib.parse import urlparse
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from addons_xml_generator import ADDONS, ROOT, release_files


class Repository(unittest.TestCase):
    def test_published_files(self):
        for path, content in release_files(ROOT).items():
            self.assertTrue(path.is_file(), str(path))
            self.assertEqual(path.read_bytes(), content, str(path))

    def test_index_and_repository_urls(self):
        index = ET.parse(ROOT / "addons.xml").getroot()
        self.assertEqual({a.get("id") for a in index}, set(ADDONS))
        repository = index.find("addon[@id='repository.darkxanter.anidb']")
        directory = repository.find("extension[@point='xbmc.addon.repository']/dir")
        base = "/darkxanter/scudlee-xbmc-addons/master/"
        for tag in ("info", "checksum", "datadir", "artdir"):
            url = urlparse(directory.findtext(tag))
            self.assertEqual((url.scheme, url.netloc), ("https", "raw.githubusercontent.com"))
            self.assertTrue(url.path.startswith(base))
            self.assertTrue((ROOT / url.path.removeprefix(base)).exists())
        self.assertEqual(directory.find("checksum").get("verify"), "sha256")
        self.assertEqual(directory.findtext("hashes"), "sha256")
        self.assertEqual((ROOT / "addons.xml.sha256").read_text(), hashlib.sha256((ROOT / "addons.xml").read_bytes()).hexdigest())
        for addon in index:
            name, version = addon.get("id"), addon.get("version")
            path = ROOT / "repo" / name / f"{name}-{version}.zip"
            with ZipFile(path) as archive:
                self.assertEqual(ET.fromstring(archive.read(f"{name}/addon.xml")).attrib, addon.attrib)
            self.assertEqual(path.with_suffix(".zip.sha256").read_text(), hashlib.sha256(path.read_bytes()).hexdigest())

    def test_release_requires_version_bump_and_updates_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for addon_id in ADDONS:
                shutil.copytree(ROOT / addon_id, root / addon_id)
                version = ET.parse(root / addon_id / "addon.xml").getroot().get("version")
                folder = root / "repo" / addon_id
                folder.mkdir(parents=True)
                package = f"{addon_id}-{version}.zip"
                shutil.copyfile(ROOT / "repo" / addon_id / package, folder / package)
            name = "repository.darkxanter.anidb"
            manifest = root / name / "addon.xml"
            old_version = ET.parse(manifest).getroot().get("version")
            previous = root / "repo" / name / f"{name}-{old_version}.zip"
            previous_bytes = previous.read_bytes()
            with (root / name / "changelog.txt").open("a") as f:
                f.write("Simulated change\n")
            with self.assertRaisesRegex(ValueError, "bump addon.xml version"):
                release_files(root)
            major, minor, patch = map(int, old_version.split("."))
            new_version = f"{major}.{minor}.{patch+1}"
            manifest.write_text(manifest.read_text().replace(f'version="{old_version}"', f'version="{new_version}"', 1))
            outputs = release_files(root)
            new_package = previous.with_name(f"{name}-{new_version}.zip")
            self.assertIn(new_package, outputs)
            self.assertEqual(outputs[new_package.with_suffix(".zip.sha256")], hashlib.sha256(outputs[new_package]).hexdigest().encode())
            self.assertEqual(ET.fromstring(outputs[root / "addons.xml"]).find(f"addon[@id='{name}']").get("version"), new_version)
            self.assertEqual(previous.read_bytes(), previous_bytes)


if __name__ == "__main__":
    unittest.main()
