#!/bin/sh
# Hand /config and /state to PUID:PGID, then run RipAudit as that user.
# Releases up to 0.2.3 ran as root, so an update has to take over their files.
set -eu

start() {
    exec "$@" /usr/bin/tini -- python serve.py
}

[ "$(id -u)" = 0 ] || start env

PUID="${PUID:-99}"
PGID="${PGID:-100}"
case "${PUID}${PGID}" in
    *[!0-9]*)
        echo "PUID and PGID must be numbers." >&2
        exit 1
        ;;
esac
[ "$PUID" != 0 ] || start env

drop="setpriv --reuid=$PUID --regid=$PGID --clear-groups --no-new-privs"
for folder in /config /state; do
    [ -d "$folder" ] || mkdir -p "$folder"
    find "$folder" -xdev ! \( -uid "$PUID" -gid "$PGID" \) \
        -exec chown -h "$PUID:$PGID" {} + 2>/dev/null || true
done

for folder in /config /state; do
    if ! $drop test -w "$folder" 2>/dev/null; then
        echo "Warning: user $PUID:$PGID cannot write to $folder. Running as root." >&2
        start env
    fi
done
# shellcheck disable=SC2086
start $drop
