# Darkxanter AniDB Repository

This fork of [ScudLee's Kodi addons](https://github.com/ScudLee/scudlee-xbmc-addons) publishes the maintained AniDB TV show scraper, its common library (including the integrated title picker in the TV scraper), the standalone Library Repair utility, and the Kodi repository itself. Older movie scraper packages and the original ScudLee repository remain in the source tree for reference; they are not advertised by this repository.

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

As of AniDB TV Shows Scraper 3.0.0 the scraper itself is native Python. The title picker is built in. If previously installed, disable the separate historical **AniDB Title Picker** (`context.anidb.titlepicker`) to avoid duplicate menu items.

Open Videos → Files → your anime folder → context menu → **Choose AniDB title** / **Reset chosen AniDB title**. In TV shows view these items appear on TV show entries. If the skin hides add-on context items, use the identical actions in the scraper's General settings; they show a list of AniDB TV shows from the library. Restart Kodi after installation if items have not been registered.

The override remains stored by AniDB ID in the scraper profile (`special://profile/addon_data/metadata.tvshows.anidb.net.mod/title-overrides/<aid>.json`). The Python scraper reads it directly on every show detail fetch. No background service, local HTTP port, authentication, changes to media directories or direct database writes are required.

The new implementation uses Kodi's existing Python scraper actions and retains the same add-on ID, existing source settings, AniDB unique IDs, episode guide and S/E numbering. The external legacy TVDB v2 endpoints may be unavailable; AniDB metadata remains usable. Local NFO metadata can bypass the scraper as before.

Since 3.0.1, **Reset chosen AniDB title** resolves the automatic title by the existing AniDB ID using the add-on's global language/title and mapping settings, then updates only the library title and removes the saved preference after confirmation. It does not trigger a metadata refresh, search by name, or import NFO files. Per-source scraper settings are not exposed to this context action; a later full scrape may apply a different title when those settings or a full NFO differ. The external bulk updater does not set persistent preferences; it can change a library title but the next successful scraper refresh applies the saved choice.

Kodi may use local full NFO metadata instead of invoking the scraper. Such a refresh does not execute the Python scraper. Back up your Kodi profile to preserve individual choices.


## Repair TV show viewing history after folder renames

Install **Library Repair** (`script.library.repair`) from Darkxanter AniDB Repository → Program add-ons. This independent Kodi utility works with any TV scraper. After moving or renaming a folder, scan the new location first. **Do not clean the library before repairing it**, since the old records contain the viewing history.

Run Library Repair from Program add-ons (all TV shows or a single show), or use the **Library Repair** context action on a TV show or episode. Review the proposed old and current file pairs, then confirm the history transfer. Only after Kodi confirms every transfer will the utility ask separately whether to remove the old entries. Decline removal to retain them. No media files are deleted, no direct database writes or external web services are used.

Matching requires the same Kodi TV show or a shared non-conflicting AniDB/TMDB/TVDB/IMDb show ID. Episodes match by a shared non-conflicting provider episode ID, or season/episode numbers when IDs do not conflict. The utility requires exactly one available counterpart and positive evidence that the old file is missing (a readable, nonempty parent/ancestor listing). It skips ambiguous matches, multi-episode/shared file paths, unsupported virtual paths and unreachable sources. It handles duplicated episodes inside one TV show as well as separate obsolete shows; a whole show is removed only when every old episode has a counterpart in one other show and the old directory is confirmed missing.

Viewing counts use the maximum, not the sum, to avoid double-counting on repeat runs. Last-played dates use the latest; Since 1.0.1 an existing positive resume point on the current file is always preserved, even if a stale record has a newer last-played date or a different resume point. If the current file has no bookmark, a positive resume point may be restored from the latest activity (a more recent completed viewing does not resurrect an older bookmark). The transfer never sends a zero resume position to Kodi. Kodi may generate a last-played timestamp if a watched episode has no stored date. Only these playback fields are merged; other metadata is not migrated. Any unconfirmed transfer or changed identity/path/history prevents removal. A cancelled or partially failed transfer can be retried without increasing counts. Keep a Kodi backup before deleting old library entries, and avoid playback or scanning during the operation; Kodi JSON-RPC does not expose a transactional compare-and-swap operation.
