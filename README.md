# RipAudit

RipAudit measures each movie file in your Plex library, compares it with the runtime TMDB lists, and shows the ones to check. It is meant to catch rips that stopped early. It only reads media and never changes it. A matching runtime is not proof that a rip is complete.

![The Gaps page](docs/assets/gaps.png)

The movies in this picture are made up.

## Install

On Unraid, follow [docs/unraid-installation.md](docs/unraid-installation.md). Anywhere else:

```bash
docker run -d \
  --name ripaudit \
  --restart unless-stopped \
  -p 8787:8787 \
  -e TZ=America/Chicago \
  -e PUID=99 -e PGID=100 \
  -v /path/to/appdata/config:/config \
  -v /path/to/appdata/state:/state \
  -v /path/to/movies:/data:ro \
  ghcr.io/justuspost/ripaudit:latest
```

Open port 8787. The first page asks for your Plex URL and token, the ID of each movie library, and a free TMDB API Read Access Token.

There is no password. Anyone on your network can open RipAudit, so do not forward its port to the internet.

If Plex shows a different path for the same file, add a path mapping under Settings > Files.

## Update

`latest` is always the newest release. On Unraid, use **Check for Updates** and **Apply Update**, the same as any other container. With Docker, pull the image and create the container again with the same folders.

Settings, results and checks are in `/config` and `/state`, so they are kept. Before a release changes the database, RipAudit saves a copy beside it, named `ripaudit.sqlite3.before-v1-<time>.bak`. A scan that an update interrupts starts again by itself.

To go back, set the image to an earlier version, such as `ghcr.io/justuspost/ripaudit:0.2.3`.

## Pages

| Page | Contents |
|---|---|
| Gaps | Files that may be incomplete, largest gap first, then files that run long. Marking a file good to go hides it here. |
| Inventory | Every result, including the ones that match. |
| Duplicates | Movies you have in more than one version, with the highest quality one marked. |
| Not found | No runtime on TMDB, or a movie file Plex has not added. No file is missing. |
| Errors | Files that could not be read, files still settling, and failed lookups. |
| Scans | Start a scan, set the timer, and see earlier scans. |
| Settings | Connections, runtime limits, path mappings and notifications. |

Select a title for its details. There you can add a note to a check, enter the runtime from the disc case, correct a wrong TMDB match, or measure the file again.

## How a file is judged

| Result | Default limit |
|---|---|
| Too short, so possibly incomplete | More than 2 minutes or 3 percent short |
| Too long | More than 5 minutes or 10 percent long |

The smaller of the two limits applies, so a 24-minute film missing 4 minutes is never passed because of a fixed allowance in minutes. TMDB lists whole minutes, so a difference under 1 minute is never flagged. Changing a limit updates the results at once.

A good to go check belongs to one exact file. If the file changes, it returns to review.

If the media folder is empty, or most files are missing, the scan fails and the earlier results are kept.

## How duplicates are compared

Versions of a movie are matched by TMDB ID, so copies in different Plex libraries are found too. They are ranked by resolution, then HDR, then compression, then Dolby Vision, then the best audio track.

The page says to check first when the best version may be incomplete, runs a different length, is a different edition or 3D, is much more compressed, or lacks an audio or subtitle language the other one has. The details come from Plex, and from the file itself when Plex does not have them. Neither can reveal an upscaled picture.

RipAudit never deletes anything. On Unraid, select **Open folder** beside a version to open its folder in the Unraid file manager, and delete the file there. Anywhere else, remove it in Plex or on the server. Then scan again.

The links use the address you opened RipAudit with. If they do not open the right place, set the media folder and the Unraid address under Settings > Files.

Select **Keep all versions** to hide a movie you want in more than one version.

## Settings from the container

| Variable | Default | Use |
|---|---|---|
| `PUID`, `PGID` | `99`, `100` | The user and group that run RipAudit. They must be able to read your media. |
| `TZ` | `America/Chicago` | Time zone for the pages and the daily summary. |
| `RIPAUDIT_PORT` | `8787` | Port inside the container. |
| `RIPAUDIT_ACCESS_LOG` | off | Set to `1` to log each request. |

## Back up

Stop the container and copy the `config` and `state` folders. To restore, put them back and start the container. `config` holds your Plex and TMDB tokens, so keep the copy private.

## Privacy and security

RipAudit contacts your Plex server, TMDB, and an ntfy server or webhook if you set one. TMDB receives movie IDs only. There is no telemetry. See [SECURITY.md](SECURITY.md).

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt   # ffmpeg is also needed
ruff check . && ruff format --check .
python -m unittest discover -s tests
python scripts/container_test.py IMAGE ghcr.io/justuspost/ripaudit:latest
```

The tests use stand-ins for Plex and TMDB. The last command installs the published image, updates it to `IMAGE` on the same folders, and rolls back.

To release, change `app/version.py`, add the same version to `CHANGELOG.md`, and merge to `main`. The release workflow runs every test, then publishes the image and moves `latest`. A merge without a new version is tested but not published.

## Credits

This product uses the TMDB API but is not endorsed or certified by TMDB. RipAudit is not affiliated with Plex, TMDB or Unraid. The Inter font is included under the [SIL Open Font License](app/static/inter-OFL.txt). RipAudit is available under the [MIT License](LICENSE).
