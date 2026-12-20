# Darkxanter AniDB Repository

This fork of [ScudLee's Kodi addons](https://github.com/ScudLee/scudlee-xbmc-addons) publishes the maintained AniDB TV show scraper and its common library, plus the Kodi repository itself. Older movie scraper packages and the original ScudLee repository remain in the source tree for reference; they are not advertised by this repository.

## Install once in Kodi (21 Omega / LibreELEC 12)

1. Download [repository.darkxanter.anidb-1.0.0.zip](https://raw.githubusercontent.com/darkxanter/scudlee-xbmc-addons/master/repo/repository.darkxanter.anidb/repository.darkxanter.anidb-1.0.0.zip).
2. In Kodi, enable **Unknown sources** if necessary, then choose **Add-ons → Install from zip file** and select the downloaded repository ZIP.
3. Open **Add-ons → Install from repository → Darkxanter AniDB Repository**. Install the AniDB TV show scraper. If it or the common library was already installed manually or from a different repository, open its add-on information, choose **Versions** (or **Update**), and select the version from Darkxanter AniDB Repository. Install the common library from this repository first if it was also installed manually. No need to uninstall the existing scraper or remove your library.
4. In **Settings → System → Add-ons → Updates**, select **Install updates automatically**. Make sure auto-update is enabled for the individual add-ons.

Kodi periodically fetches the repository index directly from GitHub and downloads newer versions. The repository and add-on IDs remain unchanged across later updates.

## Publish an update

Requires Python 3 only, no GitHub Actions or external packages.

1. Edit the relevant add-on sources and increase the version in its `addon.xml`. Update the changelog and, where needed, the minimum library dependency.
2. Run:

   ```sh
   python3 addons_xml_generator.py
   python3 addons_xml_generator.py --check
   python3 -m unittest discover -s tests -v
   ```

3. Commit the changed sources, generated `addons.xml` and checksum files, and new or updated files under `repo/` together. Push the commit to `master`.

The generator retains old ZIPs and refuses to overwrite a versioned package if its source differs: bump the add-on version first. It generates SHA-256 checksums for the index and packages, and retains the old index MD5 for compatibility. To verify the checked-out repository without writing anything, use `--check`.

GitHub raw URLs and the `master` branch are defined in `repository.darkxanter.anidb/addon.xml`. If the URLs change, increase the repository add-on version.
