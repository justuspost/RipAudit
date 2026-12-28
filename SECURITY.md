# Security

Report a vulnerability privately through **Report a vulnerability** on the repository's Security tab, if it is shown, or open an issue that asks for a private contact without giving details. Never include a real token. Fixes are made in the newest release.

## What RipAudit does

- It runs as an unprivileged user (`PUID` and `PGID`). It starts as root only to take ownership of `/config` and `/state`. It writes a warning to the log if it cannot switch.
- There is no default password. Setup needs a one-time token from the server's own files.
- The password is stored as a salted PBKDF2 hash. Five wrong attempts from one address in five minutes block that address until the window passes.
- Sessions are kept on the server, end after 30 days without use, and end when the password changes.
- Plex, TMDB and notification tokens are stored as plain text in `/config`, readable only by RipAudit's user. They are never sent to the browser or written to the log.
- Media is mounted read-only, and files outside the media folder are refused.

RipAudit uses plain HTTP. Keep it on your own network, or put it behind a reverse proxy with HTTPS. Do not forward its port to the internet.
