#!/usr/bin/env python3
"""Build or verify the maintained Kodi repository (standard library only)."""

import argparse
import hashlib
import io
from pathlib import Path
import re
import sys
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
ADDONS = (
    "metadata.common.anidb.net",
    "metadata.tvshows.anidb.net.mod",
    "repository.darkxanter.anidb",
    "context.anidb.titlepicker",
)


def addon_files(root, addon_id):
    directory = root / addon_id
    files = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink: {path}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def make_zip(files):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in files.items():
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compresslevel=9)
    return buffer.getvalue()


def verify_zip(data, files):
    with ZipFile(io.BytesIO(data)) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        return (
            len(names) == len(files)
            and set(names) == set(files)
            and archive.testzip() is None
            and all(archive.read(name) == content for name, content in files.items())
        )


def release_files(root):
    """Prepare outputs without writes; refuse to overwrite a published version."""
    outputs = {}
    manifests = []
    for addon_id in ADDONS:
        files = addon_files(root, addon_id)
        manifest = files[f"{addon_id}/addon.xml"]
        addon = ET.fromstring(manifest)
        version = addon.get("version", "")
        if addon.tag != "addon" or addon.get("id") != addon_id:
            raise ValueError(f"Invalid add-on manifest: {addon_id}")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise ValueError(f"Expected a numeric x.y.z version: {addon_id}: {version}")
        manifests.append(manifest.decode("utf-8").split("?>", 1)[-1].strip())
        directory = root / "repo" / addon_id
        package = directory / f"{addon_id}-{version}.zip"
        if package.exists():
            data = package.read_bytes()
            if not verify_zip(data, files):
                raise ValueError(f"{package.name} differs from source; bump addon.xml version before publishing")
        else:
            data = make_zip(files)
        outputs[package] = data
        outputs[package.with_suffix(".zip.sha256")] = hashlib.sha256(data).hexdigest().encode("ascii")
        for filename in ("icon.png", "changelog.txt", "fanart.jpg"):
            name = f"{addon_id}/{filename}"
            if name in files:
                outputs[directory / filename] = files[name]

    index = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<addons>\n'
             + "\n\n".join(manifests) + "\n</addons>\n").encode("utf-8")
    ET.fromstring(index)
    outputs[root / "addons.xml"] = index
    outputs[root / "addons.xml.sha256"] = hashlib.sha256(index).hexdigest().encode("ascii")
    # Retained for compatibility with existing consumers of the old index.
    outputs[root / "addons.xml.md5"] = hashlib.md5(index).hexdigest().encode("ascii")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify packages and index without writing files")
    args = parser.parse_args()
    try:
        outputs = release_files(ROOT)
        changes = [path for path, data in outputs.items() if not path.is_file() or path.read_bytes() != data]
        if args.check:
            if changes:
                for path in changes:
                    print(f"Out of date: {path.relative_to(ROOT)}", file=sys.stderr)
                return 1
            print("Repository index, packages and checksums are up to date")
        else:
            for path in changes:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(outputs[path])
                print(f"Updated: {path.relative_to(ROOT)}")
            print(f"Repository ready ({len(changes)} changes)")
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        print(f"Build failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
