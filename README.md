# RipAudit

RipAudit compares each Plex movie version with the TMDB runtime and lists the ones to review: short runtimes, long or different cuts, missing expected runtimes, and file-check errors. It does not modify media. A runtime match is not proof that a rip is complete.

Version 0.2.1 is the installable container for the scanner that reads a Plex movie library. It is not an Unraid Community Applications listing. The older file-discovery MVP remains on `feature/ripaudit-mvp` and is not this release.

## Install on the existing Unraid server

This keeps the current config, scan database, reports, and read-only media mount. It does not delete the previous container.

```bash
cd /mnt/user/appdata/ripaudit
git clone --branch v0.2.1 --depth 1 https://github.com/justuspost/RipAudit.git src-0.2.1
docker build -t ripaudit:0.2.1 src-0.2.1

docker stop ripaudit-web
docker rename ripaudit-web "ripaudit-web-before-0.2.0-$(date +%Y%m%d-%H%M%S)"

docker run -d \
  --name ripaudit-web \
  --restart unless-stopped \
  -p 8787:8787 \
  -e TZ=America/Chicago \
  -e RIPAUDIT_PORT=8787 \
  --mount type=bind,src=/mnt/user/appdata/ripaudit/config,dst=/config \
  --mount type=bind,src=/mnt/user/appdata/ripaudit/state,dst=/state \
  --mount type=bind,src=/mnt/user/appdata/ripaudit/reports,dst=/reports,readonly \
  --mount type=bind,src=/mnt/user/media,dst=/data,readonly \
  ripaudit:0.2.1
```

Open `http://<server>:8787/` and sign in with the existing admin password. Home is the gap list. The menu also has Full inventory, Not found, Errors & warnings, Scans, Settings, and Reports.

Plex must report file paths that exist under `/data` in this container. That is the path check the current scanner already uses.

## Update

From the source checkout:

```bash
cd /mnt/user/appdata/ripaudit/src-0.2.1
git fetch --tags
git checkout v0.2.1
docker build -t ripaudit:0.2.1 .
docker stop ripaudit-web
docker rm ripaudit-web
docker run -d \
  --name ripaudit-web \
  --restart unless-stopped \
  -p 8787:8787 \
  -e TZ=America/Chicago \
  -e RIPAUDIT_PORT=8787 \
  --mount type=bind,src=/mnt/user/appdata/ripaudit/config,dst=/config \
  --mount type=bind,src=/mnt/user/appdata/ripaudit/state,dst=/state \
  --mount type=bind,src=/mnt/user/appdata/ripaudit/reports,dst=/reports,readonly \
  --mount type=bind,src=/mnt/user/media,dst=/data,readonly \
  ripaudit:0.2.1
```

Do not delete `/mnt/user/appdata/ripaudit/config` or `/mnt/user/appdata/ripaudit/state`. Those hold the credentials, scan history, and validation checks.

When `ghcr.io/justuspost/ripaudit:0.2.1` is public, Unraid can use that image instead of a local build. The template is `unraid/ripaudit.xml`. Changing the published host port is done in the container settings, then the container is recreated. The Settings page cannot do that.

## New install

Use the same `docker run` with empty config and state directories. On first open, read the setup token from `/mnt/user/appdata/ripaudit/config/setup-token`, then create the admin password and enter the Plex and TMDB settings. The token is not shown in the browser.

## What the pages mean

| Page | Contents |
|---|---|
| Home / Gaps | Runtime differences. Validated rows are hidden until you choose Show validated. |
| Full inventory | Every result row from the latest completed full scan, including passes. |
| Not found | No expected runtime. This does not mean the file is missing. |
| Errors & warnings | Probe warnings, file-check failures, and other non-gap statuses. |
| Scans | Start a full scan, or set the hours between automatic full scans. 0 turns the timer off. |
| Settings | Plex, TMDB, password, and connection tests. Blank token fields keep the stored token. |
| Reports | Older CSV files already saved in `/reports`. |

The validation check is per version. A later scan records file size and modification time. If that identity changes, the check no longer applies and the row returns to Gaps.

## Rollback

```bash
docker stop ripaudit-web
docker rm ripaudit-web
docker rename ripaudit-web-before-0.2.0-<timestamp> ripaudit-web
docker start ripaudit-web
```

Use the timestamped name created by the install command. The old container still has the previous host-network startup command.

## Development

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Tests do not call Plex or TMDB. They do not prove a full-library scan on a server.
