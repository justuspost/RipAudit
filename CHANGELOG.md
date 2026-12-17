# Changelog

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
