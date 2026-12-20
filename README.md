# Darkxanter AniDB Repository

This fork of [ScudLee's Kodi addons](https://github.com/ScudLee/scudlee-xbmc-addons) publishes the maintained AniDB TV show scraper, its common library (including the integrated title picker in the TV scraper), and the Kodi repository itself. Older movie scraper packages and the original ScudLee repository remain in the source tree for reference; they are not advertised by this repository.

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

## Bulk update TV show titles (without re-scraping)

The standalone helper `scripts/update_anidb_titles.py` uses Kodi JSON-RPC and a single AniDB title-list download. It only sends the TV show ID and new title to `VideoLibrary.SetTVShowDetails`; it does not scan, delete or rename files or episodes.

Enable Kodi's **Settings → Services → Control → Allow remote control via HTTP**. The default helper endpoint is `http://127.0.0.1:8080/jsonrpc`. For different settings use `--url`. Use `--user kodi` (or your configured username) to prompt for the HTTP password; alternatively set `KODI_USER` and `KODI_PASSWORD` in the environment.

Run on LibreELEC (Python 3, no external packages), first for one AniDB ID:

```sh
python3 scripts/update_anidb_titles.py --source 'smb://server/share/Anime/' --aid 18071 --dry-run
python3 scripts/update_anidb_titles.py --source 'smb://server/share/Anime/' --aid 18071 --apply
```

Replace the source with your exact Kodi media source. Omit `--aid` for all matching shows. The script checks that the folder exists in the immediate directory listing from Kodi, and skips shows without an AniDB ID. It does not recurse into nested sources. English is the default; change it with `--language`. It prefers official titles, then synonyms, then a main title in the requested language; if none exists, it skips the title unless `--fallback-main` is given. With `--titles-file` it can use an existing XML/gzip cache instead of downloading the list.

The default mode is read-only. `--apply` writes a timestamped rollback JSON (or the new file specified by `--backup`) before making any Kodi changes. Keep a normal Kodi backup as well. Preview/execute rollback:

```sh
python3 scripts/update_anidb_titles.py --restore anidb-titles-YYYYMMDDTHHMMSSffffffZ.json
python3 scripts/update_anidb_titles.py --restore anidb-titles-YYYYMMDDTHHMMSSffffffZ.json --apply
```

The helper skips conflicts if the current title, AniDB ID or source path no longer matches the saved plan. A later full metadata refresh may replace these names. Kodi internally processes show metadata when its update API is called, so test a single item before applying a bulk change.

Version 1.0.1 prints elapsed time, progress for source listing, library reading, title-list download and every update/verification to stderr. Use `--rpc-timeout` or `--download-timeout` to adjust the corresponding network timeout in seconds. To avoid repeated title-list downloads between preview and apply, use the same local `--titles-file` for both runs.

## Choose an alternative title inside Kodi

As of AniDB TV Shows Scraper 2.6.0 the title picker is built into the scraper itself. Update from Darkxanter AniDB Repository. If previously installed, disable or uninstall the old, separate **AniDB Title Picker** (`context.anidb.titlepicker`) to avoid duplicate menu items. Its historical ZIP is retained but no longer advertised.

Open the context menu for a TV show and choose **Choose AniDB title**. The add-on also exposes the action for video folders without a DB type; it resolves a unique matching show by path. Select English or all languages, then an official, synonym, main or short title and confirm. Selecting the current title also pins it.

The override is stored by AniDB ID in the scraper add-on profile (`special://profile/addon_data/metadata.tvshows.anidb.net.mod/title-overrides/<aid>.json`). The XML scraper reads the override after its ordinary detail chains via an integrated read-only, loopback-only Python service on port 18764. No external HTTP server, authentication, manual mapping or changes to the media directories are needed. If the local service is unavailable, ordinary scraping still works; restart Kodi and check its log if an override is not applied. The server does not expose any API on LAN interfaces.

The context menu action **Reset chosen AniDB title** removes the stored preference and requests a normal metadata refresh without refreshing episodes. Local NFO files are respected. The external bulk updater does not set persistent preferences; it can change a library title but the next successful scraper refresh applies the saved choice.

Kodi may use local full NFO metadata instead of invoking the scraper. Such a refresh does not execute the XML override chain. Back up your Kodi profile to preserve individual choices.
