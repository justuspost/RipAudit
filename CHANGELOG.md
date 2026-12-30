# Changelog

## 0.6.0

- Each version on the Duplicates page has an Open folder link. It opens the movie's folder in the Unraid file manager, where you can delete the file. RipAudit still cannot change or delete media.
- The media folder on Unraid is found automatically when it is a user share. You can set it under Settings > Files.
- Quality now comes from the details Plex stores for each movie, the same source Kometa uses. Movies with more than one version are filled in within a minute of updating, without a scan. A scan no longer has to read every file again to get it.
- A file that is too short or too long now shows the length it is expected to be.

## 0.5.0

The first scan after this update reads every file again, once, to collect its quality.

- A Duplicates page shows each movie you have in more than one version, marks the highest quality one, and says why the others are lower.
- It warns before you remove a file: when the better version may be incomplete, runs a different length, is a different edition, or lacks a language the other one has.
- Movies with more than one version are marked in Gaps and Inventory. Exports include quality and file size.
- RipAudit still cannot change or delete media.

## 0.4.0

- Removed the password, the sign-in page and the setup token. RipAudit opens directly, so keep it on your own network.
- Changing the Plex URL now needs the Plex token again, so a stored token cannot be sent to another server.
- An existing password file is ignored. It is left in place, so going back to 0.3.0 asks for that password again.

## 0.3.0

Update from 0.2.x without changing the container. Sign in once on the new sign-in page with your existing password. Results and good to go checks are kept.

Fixed:

- An empty or unmounted media share replaced the results with missing files. The scan now fails and keeps the earlier results. The same applies when Plex stops answering.
- Large losses in short films were passed. A 24-minute film missing 4.5 minutes was within the old 5-minute allowance. The smaller of the minute and percent limits now applies.
- A scan stopped by an update or restart waited for the next timer run. It now starts again by itself. A failed scan is tried again within the hour.
- Test Plex passed with a wrong token. It now checks the token and the library IDs.
- The FFprobe message behind a probe warning was not saved.
- A crafted link could send a browser to another site after a form was saved. Exported titles can no longer run as spreadsheet formulas.

Added:

- Limits you can change without another scan. A file is now flagged when it is more than 2 minutes or 3 percent short, instead of 5 minutes or 5 percent.
- A page for each file: disc runtime, TMDB match correction, notes, history, and Measure again.
- Movie files that Plex has not added, path mappings, and file names to ignore.
- Filters, sorting and JSON export.
- ntfy and webhook notifications.
- Diagnostics download without tokens, titles or paths.

Changed:

- RipAudit runs as PUID and PGID, 99:100 by default, instead of root.
- A sign-in page replaces the browser prompt. New passwords need 12 characters; existing ones still work.
- Unchanged files are not measured again, and TMDB runtimes are reused for 30 days.
- Results are kept for the last 10 scans.
- The database is copied before its format changes.
- `latest` moves only after a test that installs the previous release, updates it, and rolls back.

## 0.2.3

A connection test result appears beside its button. There is no IMDb test: the scan only connects to Plex and TMDB.

## 0.2.2

The review list leads with files that are too short, largest gap first. Files that run long are a separate group and can still be marked good. Measured and expected times are shown as hours:minutes, with the minute count beside them. Each result label explains itself when hovered. The five-movie test is removed. Scans can repeat on an interval set in whole hours; 0 leaves the timer off.

## 0.2.1

Review screens use a dark layout: sidebar, status colors on the runtime result, and a bar showing measured length against the expected runtime.

## 0.2.0

Installable Docker release of the Plex library scanner already running on Unraid.

- Home shows runtime gaps. Full inventory, Not found, and Errors & warnings are separate pages.
- Per-version "Validated — good to go" check. Validated gaps are hidden from Home and remain in the inventory.
- A replaced file gets a new file identity on the next scan and returns to review.
- Settings can replace the Plex URL, library IDs, and Plex/TMDB tokens without displaying stored tokens.
- Password change and saved-connection tests.
- Existing `/config`, `/state`, and `/reports` data is reused. Five-movie tests do not replace the full inventory.

Not in this version: a separate IMDb runtime provider, in-app port changes, and an Unraid Community Applications listing.
