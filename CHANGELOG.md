# Changelog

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
