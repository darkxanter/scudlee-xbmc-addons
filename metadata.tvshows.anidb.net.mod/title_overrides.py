"""Persistent user title overrides, one atomic file per AniDB ID."""
import json
import os
from pathlib import Path
import re
import tempfile
from xml.etree import ElementTree as ET

PORT = 18764
MAX_TITLE_LENGTH = 4096


class TitleOverrides:
    def __init__(self, profile):
        self.directory = Path(profile) / "title-overrides"

    def path(self, aid):
        if not re.fullmatch(r"[0-9]{1,12}", str(aid)):
            raise ValueError("Invalid AniDB ID")
        return self.directory / (str(aid) + ".json")

    def get(self, aid):
        path = self.path(aid)
        try:
            with path.open("rb") as stream:
                record = json.loads(stream.read(65537))
        except FileNotFoundError:
            return None
        title = record.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE_LENGTH:
            raise ValueError("Invalid saved title")
        return title

    def set(self, aid, title):
        path = self.path(aid)
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE_LENGTH:
            raise ValueError("Invalid title")
        # Ensure XML-invalid control characters cannot be stored in the scraper response.
        if any(ord(c) < 32 and c not in "\t\n\r" for c in title):
            raise ValueError("Invalid title characters")
        self.directory.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=self.directory, delete=False) as temp:
                temp_path = temp.name
                json.dump({"title": title}, temp, ensure_ascii=False)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except FileNotFoundError:
                    pass

    def clear(self, aid):
        try:
            self.path(aid).unlink()
            return True
        except FileNotFoundError:
            return False

    def response(self, aid):
        root = ET.Element("anidb-title-override")
        title = self.get(aid)
        if title:
            ET.SubElement(root, "title").text = title
        return ET.tostring(root, encoding="utf-8", short_empty_elements=False)
