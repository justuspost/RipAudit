# Security

Report a vulnerability privately through **Report a vulnerability** on the repository's Security tab, if it is shown, or open an issue that asks for a private contact without giving details. Never include a real token. Fixes are made in the newest release.

## What RipAudit does

- It runs as an unprivileged user (`PUID` and `PGID`). It starts as root only to take ownership of `/config` and `/state`. It writes a warning to the log if it cannot switch.
- There is no password. Anyone who can reach its port can see results and change settings.
- Forms carry a token, so another website open in your browser cannot change settings.
- A stored Plex or notification token is not reused when its address changes, so nobody can redirect it to their own server.
- Plex, TMDB and notification tokens are stored as plain text in `/config`, readable only by RipAudit's user. They are never sent to the browser or written to the log.
- Media is mounted read-only, and files outside the media folder are refused.

RipAudit uses plain HTTP. Keep it on your own network and do not forward its port to the internet. If you need it elsewhere, use a VPN or a reverse proxy that has its own sign-in.
